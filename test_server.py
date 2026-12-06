"""Self-test: runs torrdo against a fake qBittorrent. `python3 test_server.py`"""
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA = tempfile.mkdtemp()
os.makedirs(os.path.join(DATA, "Show", "Season 1"))
open(os.path.join(DATA, "movie.mkv"), "wb").write(b"0123456789")
open(os.path.join(DATA, "Show", "a.txt"), "wb").write(b"aaa")
open(os.path.join(DATA, "Show", "Season 1", "b.txt"), "wb").write(b"bbb")
FILE, FOLDER, PARTIAL = "a" * 40, "b" * 40, "c" * 40
TORRENTS = [
    {"hash": FILE, "name": "movie.mkv", "progress": 1, "content_path": os.path.join(DATA, "movie.mkv")},
    {"hash": FOLDER, "name": "Show", "progress": 1, "content_path": os.path.join(DATA, "Show")},
    {"hash": PARTIAL, "name": "Half", "progress": 0.5, "content_path": os.path.join(DATA, "Half")},
]
added = []


class FakeQbit(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body):
        self.send_response(code)
        if self.path.endswith("/auth/login"):
            self.send_header("Set-Cookie", "SID=abc; path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def logged_in(self):
        return "SID=abc" in self.headers.get("Cookie", "")

    def do_GET(self):
        if not self.logged_in():
            return self.send(403, b"Forbidden")
        hashes = self.path.partition("hashes=")[2]
        self.send(200, json.dumps([t for t in TORRENTS if not hashes or t["hash"] == hashes]).encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/auth/login"):
            return self.send(200, b"Ok." if b"password=qpass" in body else b"Fails.")
        if not self.logged_in():
            return self.send(403, b"Forbidden")
        added.append((self.headers["Content-Type"], body))
        self.send(200, b"Ok.")


qb = ThreadingHTTPServer(("127.0.0.1", 0), FakeQbit)
threading.Thread(target=qb.serve_forever, daemon=True).start()
os.environ.update(TORRDO_PASSWORD="correct horse", QBIT_URL="http://127.0.0.1:%d" % qb.server_port,
                  QBIT_USER="admin", QBIT_PASS="qpass")
import server  # noqa: E402  (reads env at import)

app = server.make_server("127.0.0.1", 0)
threading.Thread(target=app.serve_forever, daemon=True).start()


def req(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", app.server_port, timeout=10)
    c.request(method, path, body, headers or {})
    r = c.getresponse()
    return r, r.read()


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r, _ = req("POST", "/login", json.dumps({"password": "correct horse"}), {"X-Torrdo": "1"})
        assert r.status == 200
        cls.cookie = {"Cookie": r.getheader("Set-Cookie").split(";")[0]}

    def test_static_is_public(self):
        self.assertEqual(req("GET", "/")[0].status, 200)
        self.assertEqual(req("GET", "/icon.png")[0].status, 200)

    def test_needs_login(self):
        self.assertEqual(req("GET", "/api/torrents")[0].status, 401)
        self.assertEqual(req("GET", "/dl/" + FILE)[0].status, 401)
        forged = {"Cookie": "torrdo=9999999999." + "0" * 64}
        self.assertEqual(req("GET", "/api/torrents", headers=forged)[0].status, 401)

    def test_wrong_password_and_missing_header(self):
        self.assertEqual(req("POST", "/login", '{"password":"x"}', {"X-Torrdo": "1"})[0].status, 401)
        self.assertEqual(req("POST", "/login", '{"password":"correct horse"}')[0].status, 403)

    def test_list(self):
        r, body = req("GET", "/api/torrents", headers=self.cookie)
        self.assertEqual([t["name"] for t in json.loads(body)], ["movie.mkv", "Show", "Half"])
        self.assertNotIn("content_path", json.loads(body)[0])

    def test_single_file_and_range(self):
        r, body = req("GET", "/dl/" + FILE, headers=self.cookie)
        self.assertEqual((r.status, body), (200, b"0123456789"))
        self.assertIn("attachment", r.getheader("Content-Disposition"))
        r, body = req("GET", "/dl/" + FILE, headers={**self.cookie, "Range": "bytes=2-5"})
        self.assertEqual((r.status, body, r.getheader("Content-Range")), (206, b"2345", "bytes 2-5/10"))
        r, body = req("GET", "/dl/" + FILE, headers={**self.cookie, "Range": "bytes=-3"})
        self.assertEqual(body, b"789")
        self.assertEqual(req("GET", "/dl/" + FILE, headers={**self.cookie, "Range": "bytes=20-"})[0].status, 416)

    def test_folder_zip(self):
        r, body = req("GET", "/dl/" + FOLDER, headers=self.cookie)
        self.assertEqual(r.status, 200)
        zf = zipfile.ZipFile(io.BytesIO(body))
        self.assertIsNone(zf.testzip())
        self.assertEqual(sorted(zf.namelist()), ["Show/Season 1/b.txt", "Show/a.txt"])
        self.assertEqual(zf.read("Show/Season 1/b.txt"), b"bbb")

    def test_unfinished_and_unknown(self):
        self.assertEqual(req("GET", "/dl/" + PARTIAL, headers=self.cookie)[0].status, 409)
        self.assertEqual(req("GET", "/dl/" + "d" * 40, headers=self.cookie)[0].status, 404)
        self.assertEqual(req("GET", "/dl/../../etc/passwd", headers=self.cookie)[0].status, 404)

    def test_add_passes_multipart_through(self):
        body = b'--X\r\nContent-Disposition: form-data; name="urls"\r\n\r\nmagnet:?xt=urn:btih:abc\r\n--X--\r\n'
        hdr = {**self.cookie, "X-Torrdo": "1", "Content-Type": "multipart/form-data; boundary=X"}
        self.assertEqual(req("POST", "/api/add", body, hdr)[0].status, 200)
        self.assertEqual(added[-1], ("multipart/form-data; boundary=X", body))


if __name__ == "__main__":
    unittest.main()
