"""Self-test: runs torr.do against a fake qBittorrent. `python3 test_server.py`"""
import http.client
import io
import json
import logging
import os
import re
import socket
import struct
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA = tempfile.mkdtemp()
os.makedirs(os.path.join(DATA, "Show", "Season 1"))
open(os.path.join(DATA, "movie.mkv"), "wb").write(b"0123456789")
open(os.path.join(DATA, "Show", "a.txt"), "wb").write(b"aaa")
open(os.path.join(DATA, "Show", "Season 1", "b.txt"), "wb").write(b"bbb")
FILE, FOLDER, PARTIAL = "a" * 40, "b" * 40, "c" * 40
TORRENTS = [
    {"hash": FILE, "name": "movie.mkv", "progress": 1, "completed": 10, "save_path": DATA, "tags": "x, torrdo-ab12",
     "content_path": os.path.join(DATA, "movie.mkv")},
    {"hash": FOLDER, "name": "Show", "progress": 1, "completed": 6, "save_path": DATA,
     "content_path": os.path.join(DATA, "Show")},
    {"hash": PARTIAL, "name": "Half", "progress": 0.5, "completed": 1, "save_path": DATA,
     "content_path": os.path.join(DATA, "Half")},
]
FILES = {FOLDER: [
    {"index": 0, "name": "Show/a.txt", "size": 3, "progress": 1},
    {"index": 1, "name": "Show/Season 1/b.txt", "size": 3, "progress": 1},
    {"index": 2, "name": "Show/part.bin", "size": 10, "progress": 0.5},
    {"index": 3, "name": "../../../../etc/passwd", "size": 1, "progress": 1},  # hostile metadata
]}
posted = []
PLUGINS = [
    {"name": "prowlarr", "fullName": "Prowlarr", "enabled": True, "supportedCategories": [{"id": "all"}, {"id": "movies"}]},
    {"name": "yts", "fullName": "YTS", "enabled": True, "supportedCategories": [{"id": "all"}]},
    {"name": "mypornclub", "fullName": "MyPornClub", "enabled": True, "supportedCategories": [{"id": "all"}]},
    {"name": "broken", "fullName": "Broken", "enabled": False, "supportedCategories": [{"id": "all"}]},
]
SEARCH_RESULTS = [
    {"fileName": "Big Buck Bunny", "fileSize": 1000, "nbSeeders": 50, "nbLeechers": 2, "engineName": "Prowlarr",
     "fileUrl": "http://127.0.0.1:9696/1/download?apikey=SECRETKEY&link=x", "siteUrl": "http://127.0.0.1:9696"},
    {"fileName": "Junk", "fileSize": 1, "nbSeeders": 0, "nbLeechers": 0, "fileUrl": "javascript:alert(1)", "siteUrl": ""},
    {"fileName": "Sintel", "fileSize": -1, "nbSeeders": 9, "nbLeechers": 1, "siteUrl": "https://yts.example",
     "fileUrl": "magnet:?xt=urn:btih:" + "d" * 40},
]
search_start_code = [200]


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
        if "/search/plugins" in self.path:
            return self.send(200, json.dumps(PLUGINS).encode())
        if "/search/results" in self.path:
            off = int(self.path.partition("offset=")[2].partition("&")[0])
            return self.send(200, json.dumps({"status": "Stopped", "total": len(SEARCH_RESULTS),
                                              "results": SEARCH_RESULTS[off:]}).encode())
        if "/torrents/files" in self.path:
            h = self.path.partition("hash=")[2]
            return self.send(200, json.dumps(FILES[h]).encode()) if h in FILES else self.send(404, b"Not Found")
        hashes = self.path.partition("hashes=")[2]
        self.send(200, json.dumps([t for t in TORRENTS if not hashes or t["hash"] == hashes]).encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/auth/login"):
            return self.send(200, b"Ok." if b"password=qpass" in body else b"Fails.")
        if not self.logged_in():
            return self.send(403, b"Forbidden")
        posted.append((self.path.rpartition("/api/v2/")[2], self.headers["Content-Type"], body))
        if self.path.endswith("/search/start"):
            code = search_start_code[0]
            return self.send(code, b'{"id": 7}' if code == 200 else b"Conflict")
        if self.path.endswith(("/torrents/stop", "/torrents/start")):
            return self.send(404, b"Not Found")  # behave like qBittorrent 4.x
        self.send(200, b"Ok.")


qb = ThreadingHTTPServer(("127.0.0.1", 0), FakeQbit)
threading.Thread(target=qb.serve_forever, daemon=True).start()
os.environ.update(TORRDO_ZIPS=tempfile.mkdtemp(), TORRDO_USERS=os.path.join(tempfile.mkdtemp(), "users.json"), QBIT_URL="http://127.0.0.1:%d" % qb.server_port,
                  QBIT_USER="admin", QBIT_PASS="qpass", LOG_LEVEL="CRITICAL")
import server  # noqa: E402  (reads env at import)

server.set_password("alice", "correct horse", admin=True)
server.set_password("bob", "battery staple")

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
        r, _ = req("POST", "/login", json.dumps({"username": "Alice ", "password": "correct horse"}), {"X-Torrdo": "1"})
        assert r.status == 200
        cls.cookie = {"Cookie": r.getheader("Set-Cookie").split(";")[0]}

    def test_build_id_header(self):
        builds = {req("GET", p, headers=self.cookie)[0].getheader("X-Torrdo-Build") for p in ("/", "/api/me", "/api/nope")}
        builds.add(req("GET", "/api/torrents")[0].getheader("X-Torrdo-Build"))  # 401s too
        self.assertEqual(builds, {server.BUILD})
        self.assertRegex(server.BUILD, r"^[0-9a-f]{12}$")
        path = os.path.join(server.STATIC_DIR, "manifest.webmanifest")
        with open(path, "rb") as f:
            orig = f.read()
        try:
            with open(path, "wb") as f:
                f.write(orig + b" ")
            self.assertNotEqual(server.build_id(), server.BUILD)  # a changed file is a new build
        finally:
            with open(path, "wb") as f:
                f.write(orig)
        self.assertEqual(server.build_id(), server.BUILD)

    def test_static_is_public(self):
        self.assertEqual(req("GET", "/")[0].status, 200)
        self.assertEqual(req("GET", "/icon.png")[0].status, 200)

    def test_icon_matches_manifest(self):
        # iOS needs an opaque square apple-touch-icon; colour type 2 = RGB, no alpha
        png = req("GET", "/icon.png")[1]
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        w, h, _, colour = struct.unpack(">IIBB", png[16:26])
        self.assertEqual(colour, 2)
        manifest = json.loads(req("GET", "/manifest.webmanifest")[1])
        self.assertEqual(manifest["icons"][0]["sizes"], "%dx%d" % (w, h))

    def test_needs_login(self):
        self.assertEqual(req("GET", "/api/torrents")[0].status, 401)
        self.assertEqual(req("GET", "/dl/" + FILE)[0].status, 401)
        forged = {"Cookie": "torrdo=alice.9999999999." + "0" * 64}
        self.assertEqual(req("GET", "/api/me", headers={"Cookie": "torrdo=alice." + "9" * 5000 + "." + "0" * 64})[0].status, 401)
        self.assertEqual(req("GET", "/api/torrents", headers=forged)[0].status, 401)

    def test_wrong_password_and_missing_header(self):
        h = {"X-Torrdo": "1"}
        self.assertEqual(req("POST", "/login", '{"username":"alice","password":"x"}', h)[0].status, 401)
        self.assertEqual(req("POST", "/login", '{"username":"bob","password":"correct horse"}', h)[0].status, 401)
        self.assertEqual(req("POST", "/login", '{"username":"carol","password":"correct horse"}', h)[0].status, 401)
        self.assertEqual(req("POST", "/login", '{"password":"correct horse"}', h)[0].status, 401)
        self.assertEqual(req("POST", "/login", '{"username":"alice","password":"correct horse"}')[0].status, 403)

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
        # resuming: validators are sent, and If-Range only honours the Range while the file is unchanged
        r, _ = req("GET", "/dl/" + FILE, headers=self.cookie)
        etag, modified = r.getheader("ETag"), r.getheader("Last-Modified")
        self.assertTrue(etag and modified)
        for v in (etag, modified):
            r, body = req("GET", "/dl/" + FILE, headers={**self.cookie, "Range": "bytes=4-", "If-Range": v})
            self.assertEqual((r.status, body), (206, b"456789"))
        r, body = req("GET", "/dl/" + FILE, headers={**self.cookie, "Range": "bytes=4-", "If-Range": '"old"'})
        self.assertEqual((r.status, body), (200, b"0123456789"))

    def test_download_links_work_without_the_cookie(self):
        t = {x["hash"]: x["token"] for x in json.loads(req("GET", "/api/torrents", headers=self.cookie)[1])}
        r, body = req("GET", "/dl/%s?t=%s" % (FILE, t[FILE]))
        self.assertEqual((r.status, body, r.getheader("Content-Type")), (200, b"0123456789", "application/octet-stream"))
        self.assertEqual(req("GET", "/dl/%s/0?t=%s" % (FOLDER, t[FOLDER]))[0].status, 200)
        self.assertEqual(req("GET", "/dl/%s?t=%s" % (FOLDER, t[FILE]))[0].status, 401)  # bound to its torrent
        self.assertEqual(req("GET", "/api/torrents?t=" + t[FILE])[0].status, 401)  # only opens downloads
        user, expiry, sig = t[FILE].split(".")
        self.assertEqual(req("GET", "/dl/%s?t=%s" % (FILE, ".".join([user, str(int(expiry) + 3600), sig])))[0].status, 401)
        self.assertEqual(req("GET", "/dl/%s?t=bob.%s.%s" % (FILE, expiry, sig))[0].status, 401)

    def wait_zip(self, h, want=("ready", "failed")):
        import time
        for _ in range(100):
            z = {t["hash"]: t["zip"] for t in json.loads(req("GET", "/api/torrents", headers=self.cookie)[1])}[h]
            if z["state"] in want:
                return z
            time.sleep(0.05)
        self.fail("zip never reached %s: %s" % (want, z))

    def _post_bad_content_length(self, content_length, want_status, tail=b"abc"):
        s = socket.create_connection(("127.0.0.1", app.server_port), timeout=5)
        try:
            s.sendall((
                "POST /login HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Torrdo: 1\r\nContent-Length: %s\r\n\r\n"
                % content_length).encode() + tail)
            s.settimeout(5)
            buf = b""
            while True:
                part = s.recv(4096)
                if not part:
                    break
                buf += part
            self.assertIn(str(want_status).encode(), buf.split(b"\r\n", 1)[0])
            self.assertEqual(s.recv(4096), b"")
        finally:
            s.close()

    def test_bad_content_length(self):
        self._post_bad_content_length(-1, 400)
        self._post_bad_content_length("abc", 400)
        self._post_bad_content_length(server.MAX_BODY + 1, 413)

    def test_sweep_loop_survives_oserror(self):
        class _StopSweep(Exception):
            pass

        sweep_calls = [0]
        real_sweep = server.sweep_zips

        def flaky_sweep():
            sweep_calls[0] += 1
            if sweep_calls[0] == 1:
                raise OSError("disk vanished")
            return real_sweep()

        sleep_calls = [0]
        real_sleep = server.time.sleep

        def stop_after_second_sleep(_seconds):
            sleep_calls[0] += 1
            if sleep_calls[0] >= 2:
                raise _StopSweep()

        server.sweep_zips = flaky_sweep
        server.time.sleep = stop_after_second_sleep
        try:
            with self.assertLogs(server.log, level="WARNING") as cm:
                with self.assertRaises(_StopSweep):
                    server.sweep_loop()
            self.assertEqual(sweep_calls[0], 2)
            self.assertTrue(any("zip sweep failed" in line for line in cm.output))
        finally:
            server.sweep_zips = real_sweep
            server.time.sleep = real_sleep

    def test_idle_connection_timeout(self):
        old = server.Handler.timeout
        server.Handler.timeout = 1
        try:
            s = socket.create_connection(("127.0.0.1", app.server_port), timeout=5)
            try:
                s.settimeout(5)
                self.assertEqual(s.recv(4096), b"")
            finally:
                s.close()
        finally:
            server.Handler.timeout = old

    def test_server_error_only_before_headers(self):
        real_torrents = server.torrents

        def torrents_boom(hashes=None):
            raise OSError("boom")

        server.torrents = torrents_boom
        try:
            r, body = req("GET", "/api/torrents", headers=self.cookie)
            self.assertEqual(r.status, 502)
            err = json.loads(body)["error"]
            self.assertTrue(err.startswith("Server error"))
        finally:
            server.torrents = real_torrents

        real_ff = server.folder_files
        missing = os.path.join(DATA, "Show", "__no_such_file__.txt")

        def ff_with_ghost(folder):
            return list(real_ff(folder)) + [(missing, "Show/gone.txt")]

        server.folder_files = ff_with_ghost
        try:
            server.clear_zips()
            r, body = req("GET", "/dl/" + FOLDER, headers=self.cookie)
            self.assertEqual(r.status, 200)
            self.assertNotIn(b"Server error", body)
        finally:
            server.folder_files = real_ff

    def test_symlinks_excluded_from_zips(self):
        show = os.path.join(DATA, "Show")
        loop = os.path.join(show, "loop")
        secret = tempfile.NamedTemporaryFile(delete=False)
        secret.write(b"SECRET")
        secret.close()
        outer = os.path.join(show, "leak")
        os.symlink("loop", loop)
        os.symlink(secret.name, outer)
        try:
            listed = {arc for _, arc in server.folder_files(show)}
            self.assertNotIn("Show/loop", listed)
            self.assertNotIn("Show/leak", listed)
            server.clear_zips()
            r, body = req("GET", "/dl/" + FOLDER, headers=self.cookie)
            self.assertEqual(r.status, 200)
            zf = zipfile.ZipFile(io.BytesIO(body))
            self.assertEqual(sorted(zf.namelist()), ["Show/Season 1/b.txt", "Show/a.txt"])
            self.assertNotIn(b"SECRET", body)
            hdr = {**self.cookie, "X-Torrdo": "1"}
            req("POST", "/api/zip", json.dumps({"hash": FOLDER}), hdr)
            self.assertEqual(self.wait_zip(FOLDER)["state"], "ready")
        finally:
            os.unlink(loop)
            os.unlink(outer)
            os.unlink(secret.name)
            server.clear_zips()

    def test_prepared_zip(self):
        hdr = {**self.cookie, "X-Torrdo": "1"}
        zipit = lambda h: req("POST", "/api/zip", json.dumps({"hash": h}), hdr)
        listing = {t["hash"]: t["zip"] for t in json.loads(req("GET", "/api/torrents", headers=self.cookie)[1])}
        self.assertEqual((listing[FILE], listing[PARTIAL]), (None, None))
        self.assertEqual(listing[FOLDER]["state"], "none")
        self.assertEqual(zipit(FILE)[0].status, 409)
        self.assertEqual(zipit(PARTIAL)[0].status, 409)
        self.assertEqual(zipit("d" * 40)[0].status, 404)
        r, body = zipit(FOLDER)
        self.assertEqual(r.status, 200)
        self.assertIn(json.loads(body)["state"], ("queued", "building", "ready"))
        z = self.wait_zip(FOLDER)
        self.assertEqual(z["state"], "ready", z)
        self.assertEqual(json.loads(zipit(FOLDER)[1])["state"], "ready")  # asking again is harmless
        zp = server.zip_paths(FOLDER)[0]
        os.utime(zp, (1_000_000_000, 1_000_000_000))
        r, body = req("GET", "/dl/" + FOLDER, headers=self.cookie)
        self.assertEqual((r.status, int(r.getheader("Content-Length"))), (200, len(body)))
        self.assertIn("Show.zip", r.getheader("Content-Disposition"))
        self.assertTrue(r.getheader("ETag"))
        zf = zipfile.ZipFile(io.BytesIO(body))
        self.assertEqual(sorted(zf.namelist()), ["Show/Season 1/b.txt", "Show/a.txt"])
        self.assertEqual(zf.read("Show/a.txt"), b"aaa")
        etag = r.getheader("ETag")
        r, part = req("GET", "/dl/" + FOLDER, headers={**self.cookie, "Range": "bytes=10-", "If-Range": etag})
        self.assertEqual((r.status, part), (206, body[10:]))  # resumes: downloading doesn't change the ETag
        self.assertEqual(os.path.getmtime(zp), 1_000_000_000)
        # the folder changes: the old zip is dropped and downloads fall back to the streamed zip
        extra = os.path.join(DATA, "Show", "new.txt")
        with open(extra, "wb") as f:
            f.write(b"new")
        try:
            r, body = req("GET", "/dl/" + FOLDER, headers=self.cookie)
            self.assertEqual((r.status, r.getheader("Content-Length")), (200, None))
            self.assertIn("Show/new.txt", zipfile.ZipFile(io.BytesIO(body)).namelist())
            self.assertEqual(self.wait_zip(FOLDER, ("none",))["state"], "none")
        finally:
            os.unlink(extra)

    def test_prepared_zip_failure_expiry_and_removal(self):
        import time
        hdr = {**self.cookie, "X-Torrdo": "1"}
        spare, server.ZIP_SPARE = server.ZIP_SPARE, 1 << 62
        try:
            req("POST", "/api/zip", json.dumps({"hash": FOLDER}), hdr)
            z = self.wait_zip(FOLDER)
            self.assertEqual((z["state"], z["error"]), ("failed", "Not enough disk space on the server"))
        finally:
            server.ZIP_SPARE = spare
        req("POST", "/api/zip", json.dumps({"hash": FOLDER}), hdr)  # retry after failure
        self.assertEqual(self.wait_zip(FOLDER)["state"], "ready")
        zp, manifest, _ = server.zip_paths(FOLDER)
        old = time.time() - server.ZIP_TTL - 60
        os.utime(manifest, (old, old))
        server.sweep_zips()
        self.assertFalse(os.path.exists(zp))
        req("POST", "/api/zip", json.dumps({"hash": FOLDER}), hdr)
        self.assertEqual(self.wait_zip(FOLDER)["state"], "ready")
        self.assertEqual(req("POST", "/api/delete", json.dumps({"hash": FOLDER}), hdr)[0].status, 200)
        self.assertFalse(any(os.path.exists(p) for p in server.zip_paths(FOLDER)))
        # removing a torrent while its zip is building cancels the build and leaves nothing behind
        gate = threading.Event()
        real = server.folder_signature
        server.folder_signature = lambda e: (gate.wait(5), real(e))[1]
        try:
            req("POST", "/api/zip", json.dumps({"hash": FOLDER}), hdr)
            self.assertEqual(req("POST", "/api/delete", json.dumps({"hash": FOLDER}), hdr)[0].status, 200)
        finally:
            gate.set()
            server.folder_signature = real
        self.assertEqual(self.wait_zip(FOLDER, ("none",))["state"], "none")
        self.assertFalse(any(os.path.exists(p) for p in server.zip_paths(FOLDER)))
        # a regular user can't prepare someone else's folder; a leftover .part is swept
        server.set_password("ab12", "their password")
        u = self.login("ab12", "their password")
        self.assertEqual(req("POST", "/api/zip", json.dumps({"hash": FOLDER}), u)[0].status, 404)
        os.makedirs(server.ZIP_DIR, exist_ok=True)
        part = server.zip_paths("e" * 40)[2]
        open(part, "wb").close()
        server.sweep_zips()
        self.assertFalse(os.path.exists(part))

    def test_admin_clears_prepared_zips(self):
        hdr = {**self.cookie, "X-Torrdo": "1"}
        req("POST", "/api/zip", json.dumps({"hash": FOLDER}), hdr)
        self.assertEqual(self.wait_zip(FOLDER)["state"], "ready")
        info = json.loads(req("GET", "/api/zips", headers=self.cookie)[1])
        self.assertEqual(info["count"], 1)
        self.assertGreater(info["bytes"], 0)
        server.set_password("zed", "zed password")
        r, _ = req("POST", "/login", '{"username":"zed","password":"zed password"}', {"X-Torrdo": "1"})
        zed = {"Cookie": r.getheader("Set-Cookie").split(";")[0], "X-Torrdo": "1"}
        self.assertEqual(req("GET", "/api/zips", headers=zed)[0].status, 403)
        self.assertEqual(req("POST", "/api/zips/clear", "", zed)[0].status, 403)
        server.delete_user("zed")
        r, body = req("POST", "/api/zips/clear", "", hdr)
        self.assertEqual((r.status, json.loads(body)["freed"]), (200, info["bytes"]))
        self.assertEqual(json.loads(req("GET", "/api/zips", headers=self.cookie)[1]), {"count": 0, "bytes": 0})
        self.assertEqual(self.wait_zip(FOLDER, ("none",))["state"], "none")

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

    def test_list_has_kind_and_downloaded(self):
        body = json.loads(req("GET", "/api/torrents", headers=self.cookie)[1])
        self.assertEqual([(t["kind"], t["downloaded"]) for t in body], [("file", 10), ("folder", 6), ("file", 1)])
        self.assertEqual(body[0]["tags"], "x, torrdo-ab12")  # the UI's Mine tab filters on this

    def test_files_and_single_file_download(self):
        body = json.loads(req("GET", "/api/files/" + FOLDER, headers=self.cookie)[1])
        self.assertEqual([f["name"] for f in body][:2], ["Show/a.txt", "Show/Season 1/b.txt"])
        self.assertEqual(req("GET", "/api/files/" + "d" * 40, headers=self.cookie)[0].status, 404)
        r, data = req("GET", "/dl/%s/1" % FOLDER, headers={**self.cookie, "Range": "bytes=1-"})
        self.assertEqual((r.status, data), (206, b"bb"))
        self.assertEqual(req("GET", "/dl/%s/2" % FOLDER, headers=self.cookie)[0].status, 409)
        self.assertEqual(req("GET", "/dl/%s/3" % FOLDER, headers=self.cookie)[0].status, 404)  # escapes save_path
        self.assertEqual(req("GET", "/dl/%s/9" % FOLDER, headers=self.cookie)[0].status, 404)
        self.assertEqual(req("GET", "/dl/%s/0" % FOLDER)[0].status, 401)

    def test_pause_resume_delete(self):
        hdr = {**self.cookie, "X-Torrdo": "1"}
        for path, want in [("pause", "torrents/pause"), ("resume", "torrents/resume")]:
            self.assertEqual(req("POST", "/api/" + path, json.dumps({"hash": FILE}), hdr)[0].status, 200)
            self.assertEqual(posted[-1][0], want)  # fell back after stop/start returned 404
            self.assertEqual(posted[-1][2], ("hashes=" + FILE).encode())
        self.assertEqual(req("POST", "/api/delete", json.dumps({"hash": FILE, "deleteFiles": True}), hdr)[0].status, 200)
        self.assertEqual((posted[-1][0], posted[-1][2]), ("torrents/delete", ("hashes=%s&deleteFiles=true" % FILE).encode()))
        req("POST", "/api/delete", json.dumps({"hash": FILE, "deleteFiles": "yes"}), hdr)
        self.assertTrue(posted[-1][2].endswith(b"deleteFiles=false"))  # only a real true deletes files
        for bad in ['{"hash": "../x"}', '[]', 'nope', '{"hash": 5}']:
            self.assertEqual(req("POST", "/api/pause", bad, hdr)[0].status, 400)
        self.assertEqual(req("POST", "/api/delete", json.dumps({"hash": FILE}), {"X-Torrdo": "1"})[0].status, 401)
        self.assertEqual(req("POST", "/api/delete", json.dumps({"hash": FILE}), self.cookie)[0].status, 403)

    def test_logout_clears_cookie(self):
        r, _ = req("POST", "/logout", "", {"X-Torrdo": "1"})
        self.assertEqual(r.status, 200)
        self.assertTrue(r.getheader("Set-Cookie").startswith("torrdo=; Max-Age=0"))


    def test_me_and_cookie_names_the_user(self):
        self.assertTrue(self.cookie["Cookie"].startswith("torrdo=alice."))
        self.assertEqual(json.loads(req("GET", "/api/me", headers=self.cookie)[1]), {"user": "alice", "tag": "torrdo-alice", "admin": True})

    def test_cookie_cannot_be_moved_to_another_user(self):
        moved = {"Cookie": self.cookie["Cookie"].replace("torrdo=alice.", "torrdo=bob.")}
        self.assertEqual(req("GET", "/api/me", headers=moved)[0].status, 401)

    def test_password_change_and_deletion_end_sessions(self):
        server.set_password("dave", "first password")
        r, _ = req("POST", "/login", '{"username":"dave","password":"first password"}', {"X-Torrdo": "1"})
        dave = {"Cookie": r.getheader("Set-Cookie").split(";")[0]}
        self.assertEqual(req("GET", "/api/me", headers=dave)[0].status, 200)
        server.set_password("dave", "second password")
        self.assertEqual(req("GET", "/api/me", headers=dave)[0].status, 401)
        r, _ = req("POST", "/login", '{"username":"dave","password":"second password"}', {"X-Torrdo": "1"})
        dave = {"Cookie": r.getheader("Set-Cookie").split(";")[0]}
        server.delete_user("dave")
        self.assertEqual(req("GET", "/api/me", headers=dave)[0].status, 401)

    def add(self, body, ctype="multipart/form-data; boundary=X"):
        n = len(posted)
        r = req("POST", "/api/add", body, {**self.cookie, "X-Torrdo": "1", "Content-Type": ctype})[0]
        sent = posted[-1] if len(posted) > n else None
        return r.status, sent

    @staticmethod
    def parse(sent):
        """What qBittorrent would see: [(name, filename, data)] from the forwarded form."""
        import email.parser, email.policy
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + sent[1].encode() + b"\r\n\r\n" + sent[2])
        return [(p.get_param("name", header="content-disposition"), p.get_filename(), p.get_payload(decode=True))
                for p in msg.iter_parts()]

    def test_add_rebuilds_the_form_with_the_users_tag(self):
        torrent = bytes(range(256)) * 3 + b"\r\n--X\r\n"  # binary, even containing the client's boundary text
        body = (b'--X\r\nContent-Disposition: form-data; name="urls"\r\n\r\nmagnet:?xt=urn:btih:abc\r\n'
                b'--X\r\nContent-Disposition: form-data; name="torrents"; filename="a.torrent"\r\n'
                b'Content-Type: application/x-bittorrent\r\n\r\n' + torrent.replace(b"--X", b"--Y") + b'\r\n'
                b'--X\r\nContent-Disposition: form-data; name="savepath"\r\n\r\n/etc\r\n--X--\r\n')
        status, sent = self.add(body)
        self.assertEqual(status, 200)
        self.assertEqual(sent[0], "torrents/add")
        self.assertNotIn("boundary=X", sent[1])
        self.assertEqual(self.parse(sent), [("urls", None, b"magnet:?xt=urn:btih:abc"),
                                            ("torrents", "upload.torrent", torrent.replace(b"--X", b"--Y")),
                                            ("tags", None, b"torrdo-alice")])  # savepath dropped

    def test_client_tags_never_reach_qbittorrent(self):
        urls = b'--X\r\nContent-Disposition: form-data; name="urls"\r\n\r\nmagnet:?xt=urn:btih:abc\r\n'
        for header in [b'form-data; name="tags"', b'form-data; filename="x"; name="tags"', b"form-data; name='tags'",
                       b'form-data; name = "tags"', b"form-data; name*=UTF-8''tags", b"form-data; name*=utf-8''%74ags",
                       b'form-data;\r\n name="tags"', b'form-data; name*0="ta"; name*1="gs"', b'FORM-DATA; NAME=TAGS']:
            body = urls + b"--X\r\nContent-Disposition: " + header + b"\r\n\r\ntorrdo-bob\r\n--X--\r\n"
            status, sent = self.add(body)
            if status == 200:
                self.assertEqual([f for f in self.parse(sent) if f[0] == "tags"], [("tags", None, b"torrdo-alice")], header)
                self.assertNotIn(b"torrdo-bob", sent[2], header)
            else:
                self.assertEqual(status, 400, header)
        # duplicate boundary parameters and a preamble can't smuggle anything either
        body = urls + b'--Y\r\nContent-Disposition: form-data; name="tags"\r\n\r\ntorrdo-bob\r\n--X--\r\n'
        for ctype in ["multipart/form-data; boundary=X; boundary=Y", "multipart/form-data; boundary=Y; boundary=X"]:
            status, sent = self.add(body, ctype)
            if status == 200:  # the text may survive inside the urls value, but never as a field qBittorrent reads as tags
                self.assertEqual([f for f in self.parse(sent) if f[0] == "tags"], [("tags", None, b"torrdo-alice")], ctype)
                self.assertEqual([f[0] for f in self.parse(sent)], ["urls", "tags"], ctype)

    def test_add_rejects_empty_or_wrong_forms(self):
        self.assertEqual(self.add(b'--X\r\nContent-Disposition: form-data; name="urls"\r\n\r\n  \r\n--X--\r\n')[0], 400)
        self.assertEqual(self.add(b"not a form", "multipart/form-data; boundary=X")[0], 400)
        self.assertEqual(self.add(b"urls=x", "application/x-www-form-urlencoded")[0], 400)

    @staticmethod
    def login(user, password):
        r, _ = req("POST", "/login", json.dumps({"username": user, "password": password}), {"X-Torrdo": "1"})
        return {"Cookie": r.getheader("Set-Cookie").split(";")[0], "X-Torrdo": "1"}

    def test_regular_users_only_see_and_touch_their_own_torrents(self):
        server.set_password("ab12", "their password")  # FILE is tagged torrdo-ab12
        u = self.login("ab12", "their password")
        self.assertEqual(json.loads(req("GET", "/api/me", headers=u)[1])["admin"], False)
        self.assertEqual([t["hash"] for t in json.loads(req("GET", "/api/torrents", headers=u)[1])], [FILE])
        self.assertEqual(req("GET", "/dl/" + FILE, headers=u)[0].status, 200)
        for path in ["/dl/" + FOLDER, "/dl/%s/0" % FOLDER, "/api/files/" + FOLDER]:
            self.assertEqual(req("GET", path, headers=u)[0].status, 404, path)
        n = len(posted)
        for op in ["pause", "resume", "delete"]:
            self.assertEqual(req("POST", "/api/" + op, json.dumps({"hash": FOLDER}), u)[0].status, 404, op)
        self.assertEqual(len(posted), n)  # nothing reached qBittorrent
        self.assertEqual(req("POST", "/api/pause", json.dumps({"hash": FILE}), u)[0].status, 200)
        self.assertEqual(req("GET", "/api/users", headers=u)[0].status, 403)
        self.assertEqual(req("POST", "/api/users", '{"username":"x1","password":"12345678","admin":true}', u)[0].status, 403)
        self.assertNotIn("x1", server.load_users()["users"])

    def test_admin_manages_users(self):
        a = {**self.cookie, "X-Torrdo": "1"}
        post = lambda path, d: req("POST", path, json.dumps(d), a)[0].status
        self.assertEqual(post("/api/users", {"username": " Frank", "password": "frank pass", "admin": "yes"}), 200)
        users = json.loads(req("GET", "/api/users", headers=a)[1])
        self.assertIn({"user": "frank", "admin": False}, users)  # only a real true makes an admin
        self.assertEqual(post("/api/users", {"username": "frank", "password": "other pass"}), 400)  # exists
        self.assertEqual(post("/api/users", {"username": "bad name", "password": "other pass"}), 400)
        self.assertEqual(post("/api/users", {"username": "gina", "password": "short"}), 400)
        f = self.login("frank", "frank pass")
        self.assertEqual(post("/api/users/password", {"username": "frank", "password": "new frank pass"}), 200)
        self.assertEqual(req("GET", "/api/me", headers=f)[0].status, 401)  # old session ended
        self.assertEqual(post("/api/users/password", {"username": "nobody", "password": "whatever1"}), 404)
        self.assertNotIn("nobody", server.load_users()["users"])
        self.assertEqual(post("/api/users/delete", {"username": "alice"}), 400)  # not yourself
        self.assertEqual(post("/api/users/delete", {"username": "frank"}), 200)
        self.assertEqual(post("/api/users/delete", {"username": "frank"}), 404)
        self.assertEqual(post("/api/users", {"username": "hank", "password": "hank pass", "admin": True}), 200)
        self.assertTrue(server.is_admin("hank"))
        self.assertEqual(post("/api/users/password", {"username": "hank", "password": "new hank pass"}), 200)
        self.assertTrue(server.is_admin("hank"))  # a reset keeps the role
        server.delete_user("hank")

    def test_first_run_setup(self):
        old = server.USERS_FILE, server.setup_code
        server.USERS_FILE, server.setup_code = os.path.join(tempfile.mkdtemp(), "users.json"), None
        try:
            h = {"X-Torrdo": "1"}
            self.assertEqual(json.loads(req("GET", "/api/setup")[1]), {"needed": True})
            code = server.setup_code
            setup = lambda c, u="Root", pw="root password": req("POST", "/setup", json.dumps(
                {"code": c, "username": u, "password": pw}), h)
            self.assertEqual(setup("wrong")[0].status, 401)
            self.assertEqual(setup(None)[0].status, 401)
            self.assertEqual(setup("ünïcode")[0].status, 401)  # not a crash
            self.assertEqual(setup(code, pw="short")[0].status, 400)
            self.assertEqual(setup(code, u="bad name")[0].status, 400)
            self.assertEqual(req("POST", "/setup", json.dumps({"code": code, "username": "root",
                                                               "password": "root password"}))[0].status, 403)
            r, body = setup(code.upper())
            self.assertEqual((r.status, json.loads(body)["user"]), (200, "root"))
            root = {"Cookie": r.getheader("Set-Cookie").split(";")[0]}
            self.assertEqual(json.loads(req("GET", "/api/me", headers=root)[1])["admin"], True)
            self.assertEqual(json.loads(req("GET", "/api/setup")[1]), {"needed": False})
            self.assertEqual(setup(code, u="evil")[0].status, 409)  # a used code can't make a second admin
            self.assertEqual(list(server.load_users()["users"]), ["root"])
        finally:
            server.USERS_FILE, server.setup_code = old

    def test_concurrent_user_writes_lose_nothing(self):
        names = ["t%d" % i for i in range(8)]
        ts = [threading.Thread(target=server.set_password, args=(n, "password %s" % n)) for n in names]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertTrue(set(names) <= set(server.load_users()["users"]))
        for n in names:
            server.delete_user(n)

    def test_users_file_stores_only_salted_hashes(self):
        with open(server.USERS_FILE) as f:
            raw = f.read()
        self.assertNotIn("correct horse", raw)
        self.assertEqual(oct(os.stat(server.USERS_FILE).st_mode & 0o777), "0o600")
        with self.assertRaises(ValueError):
            server.set_password("Bad Name", "long enough")
        with self.assertRaises(ValueError):
            server.set_password("erin", "short")

    @staticmethod
    def wait_logs(cm, pred, timeout=2.0):
        deadline = time.monotonic() + timeout
        while not pred(cm.output) and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_log_level_parsing_and_config(self):
        self.assertEqual(server.parse_log_level(None), logging.INFO)
        self.assertEqual(server.parse_log_level(""), logging.INFO)
        self.assertEqual(server.parse_log_level("bogus"), logging.INFO)
        self.assertEqual(server.parse_log_level(" debug "), logging.DEBUG)
        self.assertEqual(server.parse_log_level("warning"), logging.WARNING)
        try:
            server.configure_logging("debug")
            self.assertTrue(server.log.isEnabledFor(logging.DEBUG))
            server.configure_logging("invalid-level")
            self.assertEqual(logging.getLogger().level, logging.INFO)
            self.assertFalse(server.log.isEnabledFor(logging.DEBUG))
        finally:
            server.configure_logging("CRITICAL")

    def test_logging_access_redacts_tokens_and_logs_range(self):
        tokens = {x["hash"]: x["token"] for x in json.loads(req("GET", "/api/torrents", headers=self.cookie)[1])}
        tok = tokens[FILE]
        with self.assertLogs(server.log, level="INFO") as cm:
            r, _ = req("GET", "/dl/%s?foo=1&t=%s&foot=2" % (FILE, tok))
            self.assertEqual(r.status, 200)
            etag = r.getheader("ETag")
            r2, _ = req("GET", "/dl/" + FILE, headers={**self.cookie, "Range": "bytes=2-5", "If-Range": etag})
            self.assertEqual(r2.status, 206)
            self.wait_logs(cm, lambda out: len(out) >= 2)
        joined = "\n".join(cm.output)
        self.assertNotIn(tok, joined)
        self.assertIn("user=alice GET /dl/%s?foo=1&t=<redacted>&foot=2 status=200 bytes=10 ms=" % FILE, cm.output[0])
        self.assertIn("user=alice GET /dl/%s status=206 bytes=4 ms=" % FILE, cm.output[1])
        self.assertIn("range=bytes=2-5 if-range=present", cm.output[1])

    def test_logging_static_and_poll_are_debug_only(self):
        with self.assertLogs(server.log, level="INFO") as cm:
            self.assertEqual(req("GET", "/")[0].status, 200)
            self.assertEqual(req("GET", "/icon.png")[0].status, 200)
            self.assertEqual(req("GET", "/api/torrents", headers=self.cookie)[0].status, 200)
            self.assertEqual(req("GET", "/api/me", headers=self.cookie)[0].status, 200)
            self.wait_logs(cm, lambda out: any("/api/me" in l for l in out))
        self.assertEqual(len(cm.output), 1)
        self.assertIn("GET /api/me status=200", cm.output[0])

        with self.assertLogs(server.log, level="DEBUG") as cm:
            self.assertEqual(req("GET", "/")[0].status, 200)
            self.assertEqual(req("GET", "/api/torrents", headers=self.cookie)[0].status, 200)
            self.wait_logs(cm, lambda out: any("GET /api/torrents" in l for l in out))
        joined = "\n".join(cm.output)
        self.assertIn("DEBUG:torrdo:user=- GET / status=200", joined)
        self.assertIn("DEBUG:torrdo:qbit torrents/info status=200 ms=", joined)
        self.assertIn("DEBUG:torrdo:user=alice GET /api/torrents status=200", joined)

    def test_logging_aborted_download(self):
        big_hash = "e" * 40
        big_size = 32 * 1024 * 1024
        big_path = os.path.join(DATA, "big.bin")
        with open(big_path, "wb") as f:
            f.truncate(big_size)
        TORRENTS.append({
            "hash": big_hash, "name": "big.bin", "progress": 1, "completed": big_size,
            "save_path": DATA, "tags": "torrdo-alice", "content_path": big_path,
        })
        try:
            with self.assertLogs(server.log, level="INFO") as cm:
                s = socket.create_connection(("127.0.0.1", app.server_port), timeout=10)
                try:
                    s.sendall(("GET /dl/%s HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: %s\r\n\r\n"
                               % (big_hash, self.cookie["Cookie"])).encode())
                    self.assertIn(b"200 OK", s.recv(4096))
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                finally:
                    s.close()
                self.wait_logs(cm, lambda out: any("aborted" in l for l in out))
            line = next((l for l in cm.output if "aborted" in l), "")
            self.assertIn("user=alice GET /dl/" + big_hash, line)
            self.assertRegex(line, r"bytes=\d+/%d aborted" % big_size)
        finally:
            TORRENTS.pop()
            os.unlink(big_path)

    def test_logging_auth_and_no_passwords(self):
        old = server.USERS_FILE, server.setup_code
        server.USERS_FILE, server.setup_code = os.path.join(tempfile.mkdtemp(), "users.json"), None
        try:
            with self.assertLogs(server.log, level="DEBUG") as cm:
                self.assertEqual(req("GET", "/api/setup")[0].status, 200)
                code = server.setup_code
                h = {"X-Torrdo": "1"}
                self.assertEqual(req("POST", "/setup", json.dumps({
                    "code": "badcode1", "username": "root", "password": "root-secret-pw",
                }), h)[0].status, 401)
                r, _ = req("POST", "/setup", json.dumps({
                    "code": code, "username": "root", "password": "root-secret-pw",
                }), h)
                self.assertEqual(r.status, 200)
                root_cookie = {"Cookie": r.getheader("Set-Cookie").split(";")[0], "X-Torrdo": "1"}
                self.assertEqual(req("POST", "/api/users", json.dumps({
                    "username": "erin", "password": "erin-secret-pw",
                }), root_cookie)[0].status, 200)
                self.assertEqual(req("POST", "/login", json.dumps({
                    "username": "erin", "password": "wrong-secret-pw",
                }), h)[0].status, 401)
                r2, _ = req("POST", "/login", json.dumps({
                    "username": "erin", "password": "erin-secret-pw",
                }), h)
                self.assertEqual(r2.status, 200)
                erin_cookie = {"Cookie": r2.getheader("Set-Cookie").split(";")[0], "X-Torrdo": "1"}
                self.assertEqual(req("POST", "/logout", "", erin_cookie)[0].status, 200)
                self.wait_logs(cm, lambda out: any("POST /logout" in l for l in out))
            joined = "\n".join(cm.output)
            self.assertIn("WARNING:torrdo:torr.do setup code: " + code, joined)
            self.assertIn("INFO:torrdo:setup failed: wrong code", joined)
            self.assertIn("INFO:torrdo:setup ok user=root", joined)
            self.assertIn("INFO:torrdo:login failed user=erin", joined)
            self.assertIn("INFO:torrdo:login ok user=erin", joined)
            self.assertIn("INFO:torrdo:logout user=erin", joined)
            for secret in ("badcode1", "root-secret-pw", "erin-secret-pw", "wrong-secret-pw", "qpass", "torrdo="):
                self.assertNotIn(secret, joined)
        finally:
            server.USERS_FILE, server.setup_code = old

    def test_logging_zips_and_qbit_errors(self):
        hdr = {**self.cookie, "X-Torrdo": "1"}
        with self.assertLogs(server.log, level="INFO") as cm:
            self.assertEqual(req("POST", "/api/zip", json.dumps({"hash": FOLDER}), hdr)[0].status, 200)
            self.assertEqual(self.wait_zip(FOLDER)["state"], "ready")
            manifest = server.zip_paths(FOLDER)[1]  # the sweep ages zips by their manifest
            old = time.time() - server.ZIP_TTL - 60
            os.utime(manifest, (old, old))
            server.sweep_zips()
            spare, server.ZIP_SPARE = server.ZIP_SPARE, 1 << 62
            try:
                self.assertEqual(req("POST", "/api/zip", json.dumps({"hash": FOLDER}), hdr)[0].status, 200)
                self.assertEqual(self.wait_zip(FOLDER)["state"], "failed")
            finally:
                server.ZIP_SPARE = spare
            self.assertEqual(req("POST", "/api/zips/clear", "", hdr)[0].status, 200)
            self.wait_logs(cm, lambda out: any("POST /api/zips/clear" in l for l in out))
        joined = "\n".join(cm.output)
        self.assertIn("zip %s queued" % FOLDER, joined)
        self.assertIn("zip %s started size=" % FOLDER, joined)
        self.assertIn("zip %s finished size=" % FOLDER, joined)
        self.assertIn("seconds=", joined)
        self.assertIn("zips swept count=1", joined)
        self.assertIn("zip %s failed:" % FOLDER, joined)
        self.assertIn("zips cleared count=", joined)

        old_qbit = server.QBIT
        server.QBIT = "http://127.0.0.1:1"
        try:
            with self.assertLogs(server.log, level="WARNING") as cm:
                self.assertEqual(req("GET", "/api/torrents", headers=self.cookie)[0].status, 502)
                self.wait_logs(cm, lambda out: any("qbit torrents/info" in l for l in out))
            qbit_warnings = [line for line in cm.output if "qbit torrents/info" in line]
            self.assertEqual(len(qbit_warnings), 1)
            self.assertFalse(any("request failed" in line for line in cm.output))
        finally:
            server.QBIT = old_qbit

    @unittest.skipIf(server.ec is None, "needs the cryptography package")
    def test_push_end_to_end(self):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        self.assertTrue(server.init_push())
        r, body = req("GET", "/api/push", headers=self.cookie)
        info = json.loads(body)
        self.assertTrue(info["available"])
        self.assertEqual(len(server.unb64u(info["key"])), 65)

        got, codes = [], []

        class FakePush(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                got.append((self.path, dict(self.headers), self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(codes.pop(0) if codes else 201)
                self.send_header("Content-Length", "0")
                self.end_headers()

        ps = ThreadingHTTPServer(("127.0.0.1", 0), FakePush)
        threading.Thread(target=ps.serve_forever, daemon=True).start()
        ua = ec.generate_private_key(ec.SECP256R1())
        ua_pub = ua.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        auth = os.urandom(16)
        endpoint = "http://127.0.0.1:%d/push/dev1" % ps.server_port
        sub = {"endpoint": endpoint, "keys": {"p256dh": server.b64u(ua_pub), "auth": server.b64u(auth)}}
        h = {"X-Torrdo": "1", **self.cookie}
        # only real push services are accepted
        self.assertEqual(req("POST", "/api/push/subscribe", json.dumps(sub), h)[0].status, 400)
        self.assertEqual(req("POST", "/api/push/subscribe", '{"endpoint": 1}', h)[0].status, 400)
        apple = dict(sub, endpoint="https://web.push.apple.com/x")
        not_a_point = dict(apple, keys={"p256dh": server.b64u(b"\4" + b"\1" * 64), "auth": server.b64u(auth)})
        self.assertEqual(req("POST", "/api/push/subscribe", json.dumps(not_a_point), h)[0].status, 400)
        self.assertEqual(req("POST", "/api/push/subscribe", json.dumps(dict(apple, endpoint="https://web.push.apple.com/a b")), h)[0].status, 400)
        old_allowed = server.push_allowed
        server.push_allowed = lambda e: e.startswith("http://127.0.0.1:")
        try:
            self.assertEqual(req("POST", "/api/push/subscribe", json.dumps(sub), h)[0].status, 200)
            r, body = req("POST", "/api/push/test", "{}", h)
            self.assertEqual(json.loads(body)["sent"], 1)
            path, headers, enc = got[-1]
            self.assertEqual(path, "/push/dev1")
            self.assertEqual(headers["Content-Encoding"], "aes128gcm")
            # VAPID: an ES256 JWT for this origin, signed by the key the app was given
            m = re.fullmatch(r"vapid t=([^.]+)\.([^.]+)\.([^,]+), k=(.+)", headers["Authorization"])
            self.assertEqual(m[4], info["key"])
            claims = json.loads(server.unb64u(m[2]))
            self.assertEqual(claims["aud"], "http://127.0.0.1:%d" % ps.server_port)
            self.assertGreater(claims["exp"], time.time())
            sig = server.unb64u(m[3])
            pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), server.unb64u(m[4]))
            pub.verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                       (m[1] + "." + m[2]).encode(), ec.ECDSA(hashes.SHA256()))
            # decrypt like a browser would (RFC 8291)
            salt, idlen = enc[:16], enc[20]
            as_pub, ct = enc[21:21 + idlen], enc[21 + idlen:]
            shared = ua.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
            kdf = lambda salt, info, n, ikm: HKDF(hashes.SHA256(), n, salt, info).derive(ikm)
            ikm = kdf(auth, b"WebPush: info\0" + ua_pub + as_pub, 32, shared)
            plain = AESGCM(kdf(salt, b"Content-Encoding: aes128gcm\0", 16, ikm)).decrypt(
                kdf(salt, b"Content-Encoding: nonce\0", 12, ikm), ct, None)
            self.assertEqual(json.loads(plain.rstrip(b"\2"))["title"], "Test notification")
            # bob subscribing the same device takes it over; alice no longer gets pushes there
            bob = self.login("bob", "battery staple")
            req("POST", "/api/push/subscribe", json.dumps(sub), {"X-Torrdo": "1", **bob})
            self.assertEqual(json.loads(req("POST", "/api/push/test", "{}", h)[1])["sent"], 0)
            req("POST", "/api/push/unsubscribe", json.dumps({"endpoint": endpoint}), {"X-Torrdo": "1", **bob})
            self.assertEqual(json.loads(req("POST", "/api/push/test", "{}", {"X-Torrdo": "1", **bob})[1])["sent"], 0)
            # a device the push service says is gone is forgotten
            req("POST", "/api/push/subscribe", json.dumps(sub), h)
            codes.append(410)
            self.assertEqual(json.loads(req("POST", "/api/push/test", "{}", h)[1])["sent"], 0)
            with open(server.PUSH_FILE) as f:
                self.assertNotIn("alice", json.load(f))
        finally:
            server.push_allowed = old_allowed
            ps.shutdown()
            ps.server_close()

    @unittest.skipIf(server.ec is None, "needs the cryptography package")
    def test_push_watch_zip_and_user_deletion(self):
        server.init_push()
        sent = []
        old_send = server.send_push
        server.send_push = lambda user, title, body, tag: sent.append((user, title, body, tag))

        def wait_sent(n):
            for _ in range(100):
                if len(sent) >= n:
                    return
                time.sleep(0.02)

        t = next(t for t in TORRENTS if t["hash"] == PARTIAL)
        old_tags = t.get("tags")
        try:
            done = server.watch_finished(None)
            self.assertEqual(sent, [])  # first poll only records
            t["progress"], t["tags"] = 1, "torrdo-bob, torrdo-ghost"
            done = server.watch_finished(done)
            wait_sent(1)
            self.assertEqual(sent, [("bob", "Downloaded", "Half", "done-" + PARTIAL)])
            done = server.watch_finished(done)
            t["progress"] = 0.4  # a recheck: back below 100% for a while, then done again
            done = server.watch_finished(done)
            t["progress"] = 1
            server.watch_finished(done)
            time.sleep(0.1)
            self.assertEqual(len(sent), 1)  # once only, even after the recheck
            server.notify_zip_ready(PARTIAL)
            wait_sent(2)
            self.assertEqual(sent[-1], ("bob", "Zip ready", "Half", "zip-" + PARTIAL))
        finally:
            server.send_push = old_send
            t["progress"], t["tags"] = 0.5, old_tags
        server.set_password("dave", "dave password")
        server.push_subscribe("dave", {"endpoint": "https://web.push.apple.com/x",
                                       "keys": {"p256dh": "a", "auth": "b"}})
        server.delete_user("dave")
        with open(server.PUSH_FILE) as f:
            self.assertNotIn("dave", json.load(f))

    def test_push_unavailable_without_key(self):
        old = server.vapid_key
        server.vapid_key = None
        try:
            h = {"X-Torrdo": "1", **self.cookie}
            self.assertEqual(json.loads(req("GET", "/api/push", headers=self.cookie)[1]), {"available": False, "key": ""})
            self.assertEqual(req("POST", "/api/push/subscribe", "{}", h)[0].status, 503)
            self.assertEqual(req("POST", "/api/push/unsubscribe", "{}", h)[0].status, 200)
        finally:
            server.vapid_key = old

    def test_push_allowed_hosts(self):
        ok = ["https://web.push.apple.com/abc", "https://fcm.googleapis.com/fcm/send/x",
              "https://updates.push.services.mozilla.com/wpush/v2/x", "https://db5p.notify.windows.com/w/?token=x"]
        bad = ["http://web.push.apple.com/abc", "https://evil.com/web.push.apple.com", "https://push.apple.com.evil.com/",
               "https://127.0.0.1/", "https://xpush.apple.com/", "https://u@web.push.apple.com/",
               "https://web.push.apple.com:8443/", "https://web.push.apple.com/\x00", "https://web.push.apple.com:x/"]
        self.assertTrue(all(server.push_allowed(u) for u in ok))
        self.assertFalse(any(server.push_allowed(u) for u in bad))

    def test_search_setup_and_use(self):
        admin = self.login("alice", "correct horse")
        bob = self.login("bob", "battery staple")
        if os.path.exists(server.SEARCH_FILE):
            os.remove(server.SEARCH_FILE)
        self.assertFalse(json.loads(req("GET", "/api/search", headers=bob)[1])["configured"])
        self.assertEqual(req("POST", "/api/search/start", '{"query": "bunny"}', bob)[0].status, 409)
        self.assertEqual(req("GET", "/api/search/plugins", headers=bob)[0].status, 403)
        # first setup proposes everything but adult-looking plugins
        info = json.loads(req("GET", "/api/search/plugins", headers=admin)[1])
        on = {p["name"]: p["on"] for p in info["plugins"]}
        self.assertEqual(on, {"prowlarr": True, "yts": True, "mypornclub": False, "broken": True})
        self.assertFalse(next(p for p in info["plugins"] if p["name"] == "broken")["available"])
        self.assertEqual(req("POST", "/api/search/plugins", '{"enabled": ["nope"]}', admin)[0].status, 400)
        self.assertEqual(req("POST", "/api/search/plugins", '{"enabled": ["prowlarr"]}', bob)[0].status, 403)
        self.assertEqual(req("POST", "/api/search/plugins", '{"enabled": ["prowlarr", "yts", "broken"]}', admin)[0].status, 200)
        self.assertTrue(json.loads(req("GET", "/api/search", headers=bob)[1])["configured"])
        # bob searches; only plugins that are on and enabled in qBittorrent run
        del posted[:]
        self.assertEqual(req("POST", "/api/search/start", '{"query": "  "}', bob)[0].status, 400)
        r, body = req("POST", "/api/search/start", '{"query": "bunny", "category": "movies"}', bob)
        sid = json.loads(body)["id"]
        start = urllib.parse.parse_qs(next(b for p, _, b in posted if p == "search/start").decode())
        self.assertEqual(start["plugins"], ["prowlarr|yts"])
        self.assertEqual(start["category"], ["movies"])
        r, body = req("GET", "/api/search/" + sid, headers=bob)
        res = json.loads(body)
        self.assertEqual([x["name"] for x in res["results"]], ["Big Buck Bunny", "Sintel"])  # junk URL dropped
        self.assertEqual(res["results"][1]["source"], "yts.example")
        self.assertEqual(res["results"][1]["size"], 0)  # qBittorrent's -1 (unknown) isn't shown as a size
        self.assertNotIn(b"SECRETKEY", body)  # result URLs (with indexer keys) never reach the browser
        self.assertNotIn(b"magnet:", body)
        self.assertEqual(json.loads(req("GET", "/api/search/%s?offset=1" % sid, headers=bob)[1])["results"][0]["name"], "Sintel")
        # nobody else can see or use bob's search
        self.assertEqual(req("GET", "/api/search/" + sid, headers=admin)[0].status, 404)
        self.assertEqual(req("POST", "/api/search/add", json.dumps({"id": sid, "index": 0}), admin)[0].status, 404)
        self.assertEqual(req("POST", "/api/search/add", json.dumps({"id": sid, "index": 5}), bob)[0].status, 400)
        self.assertEqual(req("POST", "/api/search/add", json.dumps({"id": sid, "index": True}), bob)[0].status, 400)
        del posted[:]
        self.assertEqual(req("POST", "/api/search/add", json.dumps({"id": sid, "index": 0}), bob)[0].status, 200)
        path, ctype, body = posted[-1]
        self.assertEqual(path, "torrents/add")
        self.assertIn(b"apikey=SECRETKEY", body)
        self.assertIn(b"torrdo-bob", body)
        # a new search replaces the old one
        json.loads(req("POST", "/api/search/start", '{"query": "sintel"}', bob)[1])["id"]
        self.assertEqual(req("GET", "/api/search/" + sid, headers=bob)[0].status, 404)
        self.assertIn("200 characters", json.loads(req("POST", "/api/search/start", json.dumps({"query": "x" * 201}), bob)[1])["error"])
        # a search nobody polls for SEARCH_TTL is gone, and freed in qBittorrent
        sid3 = json.loads(req("POST", "/api/search/start", '{"query": "old"}', bob)[1])["id"]
        server.searches[sid3]["seen"] -= server.SEARCH_TTL + 1
        del posted[:]
        self.assertEqual(req("GET", "/api/search/" + sid3, headers=bob)[0].status, 404)
        self.assertEqual({p for p, _, _ in posted}, {"search/stop", "search/delete"})
        # qBittorrent busy
        search_start_code[0] = 409
        try:
            r, body = req("POST", "/api/search/start", '{"query": "x"}', bob)
            self.assertEqual(r.status, 409)
            self.assertIn("Too many searches", json.loads(body)["error"])
        finally:
            search_start_code[0] = 200
        # a plugin installed after setup arrives off and marked new
        PLUGINS.append({"name": "newone", "fullName": "New One", "enabled": True, "supportedCategories": []})
        try:
            p = next(p for p in json.loads(req("GET", "/api/search/plugins", headers=admin)[1])["plugins"] if p["name"] == "newone")
            self.assertEqual((p["on"], p["new"]), (False, True))
        finally:
            PLUGINS.pop()
        os.remove(server.SEARCH_FILE)


if __name__ == "__main__":
    unittest.main()
