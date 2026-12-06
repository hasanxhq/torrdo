#!/usr/bin/env python3
"""torrdo: a tiny qBittorrent front end that also serves finished downloads. Standard library only."""
import hashlib
import hmac
import http.cookiejar
import json
import mimetypes
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

__version__ = "0.1.0"  # the only place the version lives

PASSWORD = os.environ["TORRDO_PASSWORD"]
QBIT = os.environ.get("QBIT_URL", "http://127.0.0.1:8080").rstrip("/")
QBIT_USER = os.environ.get("QBIT_USER", "")
QBIT_PASS = os.environ.get("QBIT_PASS", "")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8787"))
TLS_CERT = os.environ.get("TLS_CERT")
TLS_KEY = os.environ.get("TLS_KEY")

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon.png": ("icon.png", "image/png"),
}
SESSION_SECONDS = 30 * 24 * 3600
MAX_BODY = 10 * 1024 * 1024
CHUNK = 1024 * 1024
# Changing the password invalidates every session.
KEY = hashlib.sha256(b"torrdo-session:" + PASSWORD.encode()).digest()


def sign(expiry):
    return hmac.new(KEY, expiry.encode(), hashlib.sha256).hexdigest()


login_lock = threading.Lock()


def password_ok(guess):
    # shortcut: one guess per second for the whole server, not per client, since behind nginx every
    # client is 127.0.0.1. Fine with a long password; add per-IP limits if the app is exposed directly.
    with login_lock:
        ok = hmac.compare_digest(guess.encode(), PASSWORD.encode())
        if not ok:
            time.sleep(1)
        return ok


# --- qBittorrent Web API client (the SID cookie lives in the jar) ---
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def qbit_login():
    body = urllib.parse.urlencode({"username": QBIT_USER, "password": QBIT_PASS}).encode()
    req = urllib.request.Request(QBIT + "/api/v2/auth/login", body, {"Referer": QBIT})
    with opener.open(req, timeout=30) as r:
        if r.read().strip() != b"Ok.":
            raise RuntimeError("qBittorrent rejected QBIT_USER/QBIT_PASS")


def qbit(path, data=None, headers=None, retry=True):
    req = urllib.request.Request(QBIT + "/api/v2/" + path, data, {"Referer": QBIT, **(headers or {})})
    try:
        with opener.open(req, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403) and retry:
            qbit_login()
            return qbit(path, data, headers, False)
        raise


def torrents(hashes=None):
    return json.loads(qbit("torrents/info" + ("?hashes=" + hashes if hashes else "")))


def files(h):
    try:
        return json.loads(qbit("torrents/files?hash=" + h))
    except urllib.error.HTTPError as e:
        if e.code == 404:  # unknown hash
            return []
        raise


def qbit_form(path, **fields):
    return qbit(path, urllib.parse.urlencode(fields).encode())


def disposition(name):
    return "attachment; filename*=UTF-8''" + urllib.parse.quote(name)


class Handler(BaseHTTPRequestHandler):
    server_version = "torrdo/" + __version__

    def reply(self, code, body=b"", ctype="application/json", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def authed(self):
        m = re.search(r"(?:^|;)\s*torrdo=(\d+)\.([0-9a-f]{64})", self.headers.get("Cookie", ""))
        return bool(m) and int(m[1]) > time.time() and hmac.compare_digest(m[2], sign(m[1]))

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True  # client gave up mid-download
        except (urllib.error.URLError, RuntimeError, OSError) as e:
            self.log_error("upstream error: %s", e)
            try:
                self.reply(502, {"error": "qBittorrent error: %s" % e})
            except OSError:
                pass
            self.close_connection = True

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path in STATIC:
            name, ctype = STATIC[path]
            with open(os.path.join(STATIC_DIR, name), "rb") as f:
                return self.reply(200, f.read(), ctype)
        if not self.authed():
            return self.reply(401, {"error": "login"})
        if path == "/api/torrents":
            keep = ("hash", "name", "progress", "state", "size", "dlspeed", "eta", "added_on")
            return self.reply(200, [dict({k: t.get(k) for k in keep}, downloaded=t.get("completed", 0),
                                         kind="folder" if os.path.isdir(t.get("content_path") or "") else "file")
                                    for t in torrents()])
        m = re.fullmatch(r"/api/files/([0-9a-f]{40}|[0-9a-f]{64})", path)
        if m:
            return self.reply(200, [{"index": f.get("index", i), "name": f["name"], "size": f["size"],
                                     "progress": f["progress"]} for i, f in enumerate(files(m[1]))])
        m = re.fullmatch(r"/dl/([0-9a-f]{40}|[0-9a-f]{64})(?:/(\d+))?", path)
        if m:
            return self.download(m[1]) if m[2] is None else self.download_one(m[1], int(m[2]))
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        # A custom header forces a CORS preflight, so other sites (even same-site *.usbx.me apps) can't post.
        if self.headers.get("X-Torrdo") != "1":
            return self.reply(403, {"error": "missing X-Torrdo header"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self.reply(413, {"error": "too large"})
        body = self.rfile.read(length)
        if path == "/login":
            try:
                guess = json.loads(body).get("password", "")
            except (ValueError, AttributeError):
                guess = ""
            if not isinstance(guess, str) or not password_ok(guess):
                return self.reply(401, {"error": "Wrong password"})
            expiry = str(int(time.time()) + SESSION_SECONDS)
            cookie = "torrdo=%s.%s; Max-Age=%d; HttpOnly; Secure; SameSite=Strict" % (expiry, sign(expiry), SESSION_SECONDS)
            return self.reply(200, {"ok": True}, headers=[("Set-Cookie", cookie)])
        if path == "/logout":
            cookie = "torrdo=; Max-Age=0; HttpOnly; Secure; SameSite=Strict"
            return self.reply(200, {"ok": True}, headers=[("Set-Cookie", cookie)])
        if not self.authed():
            return self.reply(401, {"error": "login"})
        if path in ("/api/pause", "/api/resume", "/api/delete"):
            try:
                req = json.loads(body)
                h = req["hash"]
            except (ValueError, KeyError, TypeError):
                h = None
            if not isinstance(h, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", h):
                return self.reply(400, {"error": "expected {\"hash\": ...}"})
            if path == "/api/delete":
                qbit_form("torrents/delete", hashes=h, deleteFiles="true" if req.get("deleteFiles") is True else "false")
            else:
                # qBittorrent 5 renamed pause/resume to stop/start; older versions only know the old names.
                new, old = ("torrents/stop", "torrents/pause") if path == "/api/pause" else ("torrents/start", "torrents/resume")
                try:
                    qbit_form(new, hashes=h)
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
                    qbit_form(old, hashes=h)
            return self.reply(200, {"ok": True})
        if path == "/api/add":
            ctype = self.headers.get("Content-Type", "")
            if not ctype.startswith("multipart/form-data"):
                return self.reply(400, {"error": "expected multipart/form-data"})
            # The form uses qBittorrent's own field names (urls, torrents), so the body passes straight through.
            result = qbit("torrents/add", body, {"Content-Type": ctype})
            if result.strip() == b"Fails.":
                return self.reply(400, {"error": "qBittorrent could not add that"})
            return self.reply(200, {"ok": True})
        self.reply(404, {"error": "not found"})

    def download(self, h):
        found = torrents(h)
        if not found:
            return self.reply(404, {"error": "no such torrent"})
        t = found[0]
        if t["progress"] < 1:
            return self.reply(409, {"error": "not finished yet"})
        p = t["content_path"]
        if os.path.isdir(p):
            return self.send_zip(p)
        if os.path.isfile(p):
            return self.send_file(p)
        self.reply(404, {"error": "files not found on disk"})

    def download_one(self, h, index):
        found = torrents(h)
        if not found:
            return self.reply(404, {"error": "no such torrent"})
        t = found[0]
        f = next((f for i, f in enumerate(files(h)) if f.get("index", i) == index), None)
        if f is None:
            return self.reply(404, {"error": "no such file"})
        if f["progress"] < 1:
            return self.reply(409, {"error": "not finished yet"})
        # File names come from the torrent's metadata: never let one point outside the torrent's folder.
        for base in (t.get("save_path"), t.get("download_path")):
            if not base:
                continue
            root = os.path.realpath(base)
            p = os.path.realpath(os.path.join(root, f["name"]))
            if p.startswith(root + os.sep) and os.path.isfile(p):
                return self.send_file(p)
        self.reply(404, {"error": "file not found on disk"})

    def send_file(self, p):
        size = os.path.getsize(p)
        start, end, code = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        if m and (m[1] or m[2]):
            if m[1]:
                start = int(m[1])
                end = min(int(m[2]), size - 1) if m[2] else size - 1
            else:
                start = max(0, size - int(m[2]))
            if start > end:
                return self.reply(416, b"", "text/plain", [("Content-Range", "bytes */%d" % size)])
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", mimetypes.guess_type(p)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", disposition(os.path.basename(p)))
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        with open(p, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def send_zip(self, folder):
        # Streamed and uncompressed (media is already compressed): no temp file, but no size, so no
        # progress bar or resume on the client.
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", disposition(os.path.basename(folder) + ".zip"))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        root = os.path.dirname(folder)
        with zipfile.ZipFile(self.wfile, "w", zipfile.ZIP_STORED, strict_timestamps=False) as zf:
            for d, dirs, files in os.walk(folder):
                dirs.sort()
                for f in sorted(files):
                    full = os.path.join(d, f)
                    zf.write(full, os.path.relpath(full, root))


def make_server(host=HOST, port=PORT):
    httpd = ThreadingHTTPServer((host, port), Handler)
    if TLS_CERT:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(TLS_CERT, TLS_KEY)
        # Handshake happens in the request thread, so one slow client can't stall accept().
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    return httpd


if __name__ == "__main__":
    httpd = make_server()
    print("torrdo on %s://%s:%d" % ("https" if TLS_CERT else "http", HOST, PORT), flush=True)
    httpd.serve_forever()
