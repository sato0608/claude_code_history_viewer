"""hub モード(認証・受信・未接続判定)のテスト。"""

import gzip
import http.cookiejar
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import Auth, Broadcaster, HubSource, make_handler  # noqa: E402

PASSWORD = "test-password"
TOKEN = "t" * 32


class HubTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bus = Broadcaster()
        self.hub = HubSource(self.bus, Path(self.tmp.name) / "data.json", stale_sec=1.0)
        handler = make_handler(self.hub, self.bus, Auth(PASSWORD, TOKEN), False)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def get(self, path, opener=None):
        try:
            with (opener or self.opener).open(self.base + path, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def push(self, payload, token=TOKEN):
        req = urllib.request.Request(self.base + "/api/push", data=gzip.compress(json.dumps(payload).encode()), method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    def login(self, password):
        data = urllib.parse.urlencode({"password": password}).encode()
        try:
            with self.opener.open(self.base + "/login", data=data, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_requires_login(self):
        self.assertEqual(self.get("/api/state")[0], 401)
        self.assertEqual(self.login("wrong"), 401)
        self.assertEqual(self.get("/api/state")[0], 401)
        self.assertEqual(self.login(PASSWORD), 200)  # ログイン後は / へ転送される
        code, body = self.get("/api/state")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["mode"], "hub")

    def test_push_requires_token_and_stale_becomes_unknown(self):
        self.assertEqual(self.push({"sessions": []}, token="x" * 32)[0], 401)
        sess = {"id": "s1", "status": "running", "statusSource": "process", "title": "作業"}
        code, res = self.push({"clientName": "mac", "sessions": [sess], "logs": {"s1": [{"ts": 1, "kind": "prompt", "text": "やって"}]}})
        self.assertEqual(code, 200)
        self.assertEqual(res["received"], 1)
        self.login(PASSWORD)
        state = json.loads(self.get("/api/state")[1])
        self.assertTrue(state["online"])
        self.assertEqual(state["sessions"][0]["status"], "running")
        self.assertEqual(json.loads(self.get("/api/session/s1/log")[1])["events"][0]["text"], "やって")
        time.sleep(1.2)  # stale_sec を過ぎると Mac 未接続
        state = json.loads(self.get("/api/state")[1])
        self.assertFalse(state["online"])
        self.assertEqual(state["sessions"][0]["status"], "unknown")

    def test_data_persisted(self):
        self.push({"sessions": [{"id": "s1", "status": "ended"}]})
        self.hub._save()
        again = HubSource(self.bus, Path(self.tmp.name) / "data.json", stale_sec=1.0)
        self.assertEqual(list(again.sessions), ["s1"])
        self.assertNotEqual(again.instance, self.hub.instance)

    def raw(self, request: bytes) -> bytes:
        with socket.create_connection(self.httpd.server_address, timeout=5) as s:
            s.sendall(request)
            s.settimeout(5)
            out = b""
            while chunk := s.recv(65536):
                out += chunk
            return out

    def test_push_is_normalised(self):
        evil = '"><img src=x onerror=alert(1)>'
        code, res = self.push({
            "sessions": [
                {"id": evil, "status": "ended"}, "text", {"status": "ended"},
                {"id": "ok-1", "status": evil, "promptCount": evil, "tokens": {"output": evil}, "tools": {"Bash": evil},
                 "issues": [{"kind": evil, "text": "本文<b>"}, 3], "files": [{"path": "a", "edits": evil}], "extra": evil,
                 "segments": [[1, 2], [evil, 2]], "activeSec": float("nan"), "title": "題名"},
            ],
            "logs": {evil: [], "ok-1": [{"ts": 1, "kind": evil, "text": "本文"}, 5], "ok-2": "x"},
        })
        self.assertEqual((code, res["received"]), (200, 1))
        s = self.hub.sessions["ok-1"]
        self.assertEqual(list(self.hub.sessions), ["ok-1"])
        self.assertEqual((s["status"], s["promptCount"], s["tokens"]["output"], s["tools"]), ("unknown", 0, 0, {"Bash": 0}))
        self.assertEqual((s["issues"][0]["kind"], s["issues"][0]["text"], s["files"][0]["edits"]), ("", "本文<b>", 0))
        self.assertEqual((s["segments"], s["activeSec"], s["title"], s["commits"]), ([[1, 2]], 0, "題名", []))
        self.assertNotIn("extra", s)
        self.assertEqual(self.hub.logs, {"ok-1": [{"ts": 1, "kind": "", "tool": "", "text": "本文", "side": False}]})
        self.assertEqual(self.push([1])[0], 400)

    def test_real_summary_survives_unchanged(self):
        """本物の履歴から作った要約と会話ログは、受信しても内容が変わらない。"""
        from history_parser import HistoryStore
        subprocess.run([sys.executable, str(ROOT / "tests" / "make_demo_data.py"), self.tmp.name], check=True)
        store = HistoryStore(Path(self.tmp.name))
        store.scan()
        sessions = json.loads(json.dumps(store.all_summaries()))
        self.assertTrue(sessions)
        logs = json.loads(json.dumps({s["id"]: store.session_log(s["id"], 300) for s in sessions}))
        self.assertEqual(self.push({"sessions": sessions, "logs": logs})[1]["received"], len(sessions))
        self.assertEqual(list(self.hub.sessions.values()), sessions)
        strip = lambda ev: {k: v for k, v in ev.items() if k != "tool" or v}  # tool の無い記録には空の tool が付く
        self.assertEqual({k: [strip(e) for e in v] for k, v in self.hub.logs.items()}, logs)

    def test_body_is_not_read_before_checks(self):
        for length in ("-1", "abc", "+5", "1" * 30):
            res = self.raw(f"POST /api/push HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n".encode())
            self.assertIn(b" 400 ", res.split(b"\r\n")[0], length)
        body = b"password=" + b"a" * 5000
        res = self.raw(b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        self.assertIn(b" 413 ", res.split(b"\r\n")[0])
        # 認証前の大きな本文をメモリにためず、断る応答は送信側に届くこと
        size = 40 * 1024 * 1024
        chunk = b"x" * size
        tracemalloc.start()
        try:
            for path in ("/api/push", "/nothing"):
                req = urllib.request.Request(self.base + path, data=chunk, method="POST", headers={"Authorization": "Bearer wrong"})
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(req, timeout=20)
                self.assertEqual(cm.exception.code, 401 if path == "/api/push" else 404)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 8 * 1024 * 1024)

    def test_csp_header(self):
        with self.opener.open(self.base + "/login", timeout=5) as r:
            self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])


if __name__ == "__main__":
    unittest.main()
