#!/usr/bin/env python3
"""torrdo: a tiny qBittorrent front end that also serves finished downloads. Standard library only."""
import email.parser
import email.policy
import hashlib
import hmac
import http.cookiejar
import json
import mimetypes
import os
import re
import secrets
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

__version__ = "0.1.0"  # the only place the version lives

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
USERS_FILE = os.environ.get("TORRDO_USERS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "users.json"))
USER_RE = re.compile(r"[a-z0-9_-]{1,32}")
PBKDF2_ROUNDS = 200_000
DUMMY_SALT = "00" * 16  # hashed against for unknown users, so a wrong username takes as long as a wrong password


def tag_for(user):
    return "torrdo-" + user


# --- users: {"secret": hex, "users": {name: {"salt": hex, "hash": hex}}}, re-read on each use so
# adduser/passwd/deluser take effect without a restart ---
def load_users():
    try:
        with open(USERS_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"secret": None, "users": {}}


def save_users(data):
    tmp = USERS_FILE + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        os.fchmod(f.fileno(), 0o600)  # a leftover .tmp keeps its old mode otherwise
        json.dump(data, f, indent=1)
    os.replace(tmp, USERS_FILE)


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


def set_password(user, password):
    if not USER_RE.fullmatch(user):
        raise ValueError("usernames are 1-32 characters of a-z, 0-9, _ and -")
    if len(password) < 8:
        raise ValueError("passwords need at least 8 characters")
    data = load_users()
    data["secret"] = data.get("secret") or secrets.token_hex(32)
    salt = secrets.token_hex(16)
    data["users"][user] = {"salt": salt, "hash": hash_password(password, salt)}
    save_users(data)


def delete_user(user):
    data = load_users()
    if data["users"].pop(user, None) is None:
        raise ValueError("no such user: " + user)
    save_users(data)


def sign(user, expiry, data):
    # The user's password hash is part of the signature: a new password or a deleted user ends their sessions.
    msg = "%s.%s.%s" % (user, expiry, data["users"][user]["hash"])
    return hmac.new(bytes.fromhex(data["secret"]), msg.encode(), hashlib.sha256).hexdigest()


def session_user(cookie_header):
    m = re.search(r"(?:^|;)\s*torrdo=([a-z0-9_-]{1,32})\.(\d{1,12})\.([0-9a-f]{64})", cookie_header or "")
    if not m or int(m[2]) <= time.time():
        return None
    data = load_users()
    if m[1] not in data["users"] or not data.get("secret"):
        return None
    return m[1] if hmac.compare_digest(m[3], sign(m[1], m[2], data)) else None


login_lock = threading.Lock()


def check_login(user, password):
    # shortcut: one wrong guess per second for the whole server, not per client, since behind nginx every
    # client is 127.0.0.1. Fine with long passwords; add per-IP limits if the app is exposed directly.
    with login_lock:
        u = load_users()["users"].get(user)
        h = hash_password(password, u["salt"] if u else DUMMY_SALT)
        ok = u is not None and hmac.compare_digest(h, u["hash"])
        if not ok:
            time.sleep(1)
        return ok


def build_add_form(body, ctype, tag):
    """Rebuild an add request as a fresh multipart form: only the client's `urls` text and `torrents` files are kept,
    plus the server's own `tags`. Returns (body, content_type), or None if nothing usable was sent.

    Allow-listing beats trying to spot a client-sent `tags` field: whatever the client puts in its form (folded
    headers, RFC 2231 names, duplicate boundaries), only fields built here reach qBittorrent."""
    try:
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + ctype.encode("latin-1") + b"\r\n\r\n" + body)
    except (UnicodeEncodeError, ValueError):
        return None
    if msg.get_content_type() != "multipart/form-data" or not msg.is_multipart():
        return None
    fields = []
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        data = part.get_payload(decode=True) or b""
        if name == "urls" and data.strip():
            fields.append(("urls", None, data))
        elif name == "torrents" and data:
            fields.append(("torrents", "upload.torrent", data))
    if not fields:
        return None
    fields.append(("tags", None, tag.encode()))
    boundary = "torrdo-" + secrets.token_hex(16)
    out = []
    for name, filename, data in fields:
        disposition = 'form-data; name="%s"' % name + ('; filename="%s"' % filename if filename else "")
        out.append(b"--%s\r\nContent-Disposition: %s\r\n%s\r\n" % (
            boundary.encode(), disposition.encode(),
            b"Content-Type: application/x-bittorrent\r\n" if filename else b""))
        out.append(data + b"\r\n")
    out.append(b"--%s--\r\n" % boundary.encode())
    return b"".join(out), "multipart/form-data; boundary=" + boundary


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
        """The logged-in username, or None."""
        return session_user(self.headers.get("Cookie"))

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
        user = self.authed()
        if not user:
            return self.reply(401, {"error": "login"})
        if path == "/api/me":
            return self.reply(200, {"user": user, "tag": tag_for(user)})
        if path == "/api/torrents":
            keep = ("hash", "name", "progress", "state", "size", "dlspeed", "eta", "added_on", "tags")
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
                req = json.loads(body)
                user, guess = req.get("username", ""), req.get("password", "")
            except (ValueError, AttributeError):
                user = guess = None
            if not isinstance(user, str) or not isinstance(guess, str):
                user = guess = ""
            user = user.strip().lower()  # iOS likes to capitalise the first letter
            if not USER_RE.fullmatch(user) or not check_login(user, guess):
                return self.reply(401, {"error": "Wrong username or password"})
            data, expiry = load_users(), str(int(time.time()) + SESSION_SECONDS)
            if user not in data["users"]:  # deleted between the password check and now
                return self.reply(401, {"error": "Wrong username or password"})
            cookie = "torrdo=%s.%s.%s; Max-Age=%d; HttpOnly; Secure; SameSite=Strict" % (
                user, expiry, sign(user, expiry, data), SESSION_SECONDS)
            return self.reply(200, {"ok": True, "user": user}, headers=[("Set-Cookie", cookie)])
        if path == "/logout":
            cookie = "torrdo=; Max-Age=0; HttpOnly; Secure; SameSite=Strict"
            return self.reply(200, {"ok": True}, headers=[("Set-Cookie", cookie)])
        user = self.authed()
        if not user:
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
            # The form uses qBittorrent's own field names (urls, torrents), so the body passes through, plus
            # the adder's tag, set here so nobody can file torrents under someone else's name.
            form = build_add_form(body, ctype, tag_for(user))
            if form is None:
                return self.reply(400, {"error": "Nothing to add"})
            result = qbit("torrents/add", form[0], {"Content-Type": form[1]})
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


def cli(args):
    """python3 server.py adduser|passwd <name>  /  deluser <name>  /  users"""
    import getpass
    if args[:1] == ["users"] and len(args) == 1:
        print("\n".join(sorted(load_users()["users"])) or "(no users)")
    elif args[:1] in (["adduser"], ["passwd"]) and len(args) == 2:
        if not USER_RE.fullmatch(args[1]):
            sys.exit("usernames are 1-32 characters of a-z, 0-9, _ and -")
        exists = args[1] in load_users()["users"]
        if exists != (args[0] == "passwd"):
            sys.exit("%s: user %s" % (args[1], "already exists (use passwd)" if exists else "doesn't exist (use adduser)"))
        pw = getpass.getpass("Password for %s: " % args[1])
        if pw != getpass.getpass("Again: "):
            sys.exit("passwords don't match")
        set_password(args[1], pw)
        print("saved %s in %s" % (args[1], USERS_FILE))
    elif args[:1] == ["deluser"] and len(args) == 2:
        delete_user(args[1])
        print("deleted " + args[1])
    else:
        sys.exit("usage: server.py [adduser <name> | passwd <name> | deluser <name> | users]")


if __name__ == "__main__" and len(sys.argv) > 1:
    try:
        cli(sys.argv[1:])
    except ValueError as e:
        sys.exit(str(e))
elif __name__ == "__main__":
    if not load_users()["users"]:
        sys.exit("No users yet: run `python3 server.py adduser <name>` first.")
    httpd = make_server()
    print("torrdo on %s://%s:%d" % ("https" if TLS_CERT else "http", HOST, PORT), flush=True)
    httpd.serve_forever()
