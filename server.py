#!/usr/bin/env python3
"""torr.do: a tiny qBittorrent front end that also serves finished downloads. Standard library only."""
import base64
import contextlib
import email.parser
import email.utils
import errno
import email.policy
import fcntl
import hashlib
import hmac
import http.client
import http.cookiejar
import json
import logging
import os
import re
import queue
import secrets
import shutil
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

__version__ = "0.1.1"  # the only place the version lives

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
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
}


def build_id():
    """Short hash of the app's files: changes with a deploy, so open apps can offer to reload."""
    h = hashlib.sha256()
    for name, _ in sorted(STATIC.values()):
        with open(os.path.join(STATIC_DIR, name), "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:12]


BUILD = build_id()
SESSION_SECONDS = 30 * 24 * 3600
MAX_BODY = 10 * 1024 * 1024
CHUNK = 1024 * 1024
ZIP_DIR = os.environ.get("TORRDO_ZIPS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "zips"))
ZIP_TTL = 24 * 3600  # a prepared zip is deleted after this long without a download
ZIP_SPARE = 512 * 1024 * 1024  # keep this much disk free beyond the zip itself
USERS_FILE = os.environ.get("TORRDO_USERS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "users.json"))
USER_RE = re.compile(r"[a-z0-9_-]{1,32}")
PBKDF2_ROUNDS = 200_000
DUMMY_SALT = "00" * 16  # hashed against for unknown users, so a wrong username takes as long as a wrong password

LOG_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}
log = logging.getLogger("torrdo")


def parse_log_level(value):
    return LOG_LEVELS.get((value or "").strip().upper(), logging.INFO)


def configure_logging(level=None):
    lvl = parse_log_level(os.environ.get("LOG_LEVEL", "info") if level is None else level)
    logging.basicConfig(
        stream=sys.stderr,
        level=lvl,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        force=True,
    )


configure_logging()


def tag_for(user):
    return "torrdo-" + user


def is_mine(user, t):
    return tag_for(user) in (x.strip() for x in (t.get("tags") or "").split(","))


# --- users: {"secret": hex, "users": {name: {"salt": hex, "hash": hex, "admin": bool}}}, re-read on each use so
# adduser/passwd/deluser take effect without a restart ---
def load_users():
    try:
        with open(USERS_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"secret": None, "users": {}}


def save_users(data):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(USERS_FILE)), prefix=".users-")  # created 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, USERS_FILE)
    except BaseException:
        os.unlink(tmp)
        raise


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


login_lock = threading.Lock()  # serialises password and setup-code guesses
users_lock = threading.Lock()


@contextlib.contextmanager
def editing_users():
    """Read-modify-write users.json, one writer at a time across threads and processes (server and CLI)."""
    with users_lock, open(USERS_FILE + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = load_users()
        yield data
        save_users(data)


def set_password(user, password, admin=None, exists=None):
    """Create or update a user. admin=None keeps the user's current role (regular for a new user).
    exists=True/False refuses unless the user already exists (KeyError) / doesn't yet (ValueError)."""
    if not USER_RE.fullmatch(user):
        raise ValueError("Usernames are 1-32 characters of a-z, 0-9, _ and -")
    if len(password) < 8:
        raise ValueError("Passwords need at least 8 characters")
    salt = secrets.token_hex(16)
    h = hash_password(password, salt)
    with editing_users() as data:
        if exists is True and user not in data["users"]:
            raise KeyError(user)
        if exists is False and user in data["users"]:
            raise ValueError("%s already exists" % user)
        data["secret"] = data.get("secret") or secrets.token_hex(32)
        old = data["users"].get(user, {})
        data["users"][user] = {"salt": salt, "hash": h, "admin": bool(old.get("admin") if admin is None else admin)}


def set_admin(user, admin):
    with editing_users() as data:
        if user not in data["users"]:
            raise ValueError("no such user: " + user)
        data["users"][user]["admin"] = bool(admin)


def is_admin(user):
    return bool(load_users()["users"].get(user, {}).get("admin"))


def delete_user(user):
    with editing_users() as data:
        if data["users"].pop(user, None) is None:
            raise ValueError("no such user: " + user)
    push_unsubscribe(user)


# --- first run: while there are no users, the setup page creates the admin, guarded by a code printed to the log ---
setup_code = None


def setup_needed():
    """True while no users exist; makes sure a setup code exists and has been printed."""
    global setup_code
    with users_lock:
        if load_users()["users"]:
            return False
        if setup_code is None:
            setup_code = secrets.token_hex(4)
            log.warning("torr.do setup code: %s  (enter it on the setup page to create the admin account)", setup_code)
    return True


def run_setup(code, user, password):
    """Create the first (admin) user. Returns None on success or (status, message)."""
    global setup_code
    with login_lock:  # same 1 s penalty as logins for wrong codes
        if not setup_needed():
            return 409, "Already set up"
        if not isinstance(code, str) or not hmac.compare_digest(code.strip().lower().encode(), setup_code.encode()):
            time.sleep(1)
            log.info("setup failed: wrong code")
            return 401, "Wrong setup code"
        try:
            set_password(user, password, admin=True)
        except ValueError as e:
            log.info("setup failed: %s", e)
            return 400, str(e)
        setup_code = None
        log.info("setup ok user=%s", user)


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


# Download links carry their own short-lived signature, so they work where the session cookie isn't sent: iOS hands
# them from the home-screen app to the Safari app, which doesn't share the app's cookies. A token only opens that one
# torrent's downloads, for about a day, and dies with a password change like a session does.
def dl_token(user, h, data):
    # Whole hours, so a link doesn't change on every poll; a day, so Safari can still resume a download much later.
    expiry = str((int(time.time()) // 3600 + 25) * 3600)
    return "%s.%s.%s" % (user, expiry, sign(user, "dl-%s-%s" % (h, expiry), data))


def dl_token_user(token, h):
    m = re.fullmatch(r"([a-z0-9_-]{1,32})\.(\d{1,12})\.([0-9a-f]{64})", token or "")
    if not m or int(m[2]) <= time.time():
        return None
    data = load_users()
    if m[1] not in data["users"] or not data.get("secret"):
        return None
    return m[1] if hmac.compare_digest(m[3], sign(m[1], "dl-%s-%s" % (h, m[2]), data)) else None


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
    return multipart(fields)


def multipart(fields):
    """[(name, filename or None, bytes)] -> (body, content_type) for qBittorrent's torrents/add."""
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
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=30) as r:
            ok = r.read().strip() == b"Ok."
            ms = int((time.monotonic() - t0) * 1000)
            if not ok:
                log.warning("qbit auth/login failed: rejected credentials ms=%d", ms)
                raise RuntimeError("qBittorrent rejected QBIT_USER/QBIT_PASS")
            log.debug("qbit auth/login status=%d ms=%d", r.status, ms)
    except urllib.error.HTTPError as e:
        log.warning("qbit auth/login status=%d ms=%d", e.code, int((time.monotonic() - t0) * 1000))
        raise
    except (urllib.error.URLError, OSError) as e:
        log.warning("qbit auth/login error=%s ms=%d", getattr(e, "reason", e), int((time.monotonic() - t0) * 1000))
        raise


def qbit(path, data=None, headers=None, retry=True):
    req = urllib.request.Request(QBIT + "/api/v2/" + path, data, {"Referer": QBIT, **(headers or {})})
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=60) as r:
            body = r.read()
            log.debug("qbit %s status=%d ms=%d", path, r.status, int((time.monotonic() - t0) * 1000))
            return body
    except urllib.error.HTTPError as e:
        ms = int((time.monotonic() - t0) * 1000)
        if e.code in (401, 403) and retry:
            log.debug("qbit %s status=%d ms=%d (re-login)", path, e.code, ms)
            qbit_login()
            return qbit(path, data, headers, False)
        if e.code == 404:
            log.debug("qbit %s status=%d ms=%d", path, e.code, ms)
        else:
            log.warning("qbit %s status=%d ms=%d", path, e.code, ms)
        raise
    except (urllib.error.URLError, OSError) as e:
        log.warning("qbit %s error=%s ms=%d", path, getattr(e, "reason", e), int((time.monotonic() - t0) * 1000))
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


def redact_path(path):
    if "?" not in path:
        return path
    base, qs = path.split("?", 1)
    qs = re.sub(r"(^|&)(?:t|%74)=[^&#]*", r"\1t=<redacted>", qs, flags=re.IGNORECASE)
    return base + "?" + qs


class _CountingWriter:
    """Forwards writes to wfile while counting bytes written (for streamed zips)."""

    def __init__(self, wfile, add):
        self._wfile = wfile
        self._add = add
        self._pos = 0

    def write(self, b):
        n = self._wfile.write(b)
        self._pos += n
        self._add(n)
        return n

    def tell(self):
        return self._pos

    def flush(self):
        self._wfile.flush()

    def writable(self):
        return True

    def seekable(self):
        return False


class Handler(BaseHTTPRequestHandler):
    server_version = "torrdo/" + __version__
    timeout = 120  # per socket read/write, not per download

    def log_request(self, code="-", size="-"):
        pass

    def log_message(self, format, *args):
        log.debug(format, *args)

    def send_response(self, code, message=None):
        self._status = code
        super().send_response(code, message)

    def reply(self, code, body=b"", ctype="application/json", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self._bytes_total = len(body)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Torrdo-Build", BUILD)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)
            self._bytes_sent += len(body)

    def authed(self):
        """The logged-in username, or None."""
        return session_user(self.headers.get("Cookie"))

    def owned(self, user, h):
        """The torrent with hash h if this user may see it (admins see all, users only their own), else None."""
        found = torrents(h)
        if found and (is_admin(user) or is_mine(user, found[0])):
            return found[0]
        return None

    def session_reply(self, user):
        data, expiry = load_users(), str(int(time.time()) + SESSION_SECONDS)
        if user not in data["users"]:  # deleted between the password check and now
            return self.reply(401, {"error": "Wrong username or password"})
        self._user = user
        cookie = "torrdo=%s.%s.%s; Max-Age=%d; HttpOnly; Secure; SameSite=Strict" % (
            user, expiry, sign(user, expiry, data), SESSION_SECONDS)
        self.reply(200, {"ok": True, "user": user}, headers=[("Set-Cookie", cookie)])

    def _log_access(self):
        ms = int((time.monotonic() - self._req_start) * 1000)
        url_path = urllib.parse.urlsplit(self.path).path
        level = logging.DEBUG if (
            not self._aborted and self.command == "GET" and (url_path in STATIC or url_path == "/api/torrents")
        ) else logging.INFO
        if self._aborted:
            total = str(self._bytes_total) if self._bytes_total is not None else "-"
            bytes_str = "%d/%s aborted" % (self._bytes_sent, total)
        else:
            bytes_str = str(self._bytes_sent)
        parts = [
            "user=%s" % (self._user or "-"),
            self.command or "-",
            redact_path(self.path or "-"),
            "status=%s" % (self._status if self._status is not None else "-"),
            "bytes=%s" % bytes_str,
            "ms=%d" % ms,
        ]
        rng = self.headers.get("Range")
        if rng:
            parts.append("range=%s" % rng.strip())
        if self.headers.get("If-Range"):
            parts.append("if-range=present")
        log.log(level, " ".join(parts))

    def handle_one_request(self):
        self.command = None
        self.path = ""
        self.requestline = ""
        self.raw_requestline = b""
        self.headers = {}
        self._req_start = time.monotonic()
        self._user = None
        self._status = None
        self._bytes_sent = 0
        self._bytes_total = None
        self._aborted = False
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            self._aborted = True
            self.close_connection = True  # client gave up mid-download
        except ssl.SSLError as e:  # a failed TLS handshake (scanners, plain HTTP on the HTTPS port)
            log.debug("tls error: %s", e)
            self.close_connection = True
        except (urllib.error.URLError, RuntimeError, OSError) as e:
            if isinstance(e, urllib.error.URLError):
                log.debug("request failed: %s", e)
            else:
                log.warning("request failed: %s", e)
            try:
                if self._status is None:  # after the headers, a JSON error would land inside the download
                    self.reply(502, {"error": "Server error: %s" % e})
            except (BrokenPipeError, ConnectionResetError):
                self._aborted = True
            except OSError:
                pass
            self.close_connection = True
        finally:
            if self.command or self._status is not None:
                self._log_access()

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        if path in STATIC:
            name, ctype = STATIC[path]
            with open(os.path.join(STATIC_DIR, name), "rb") as f:
                return self.reply(200, f.read(), ctype)
        if path == "/api/setup":
            return self.reply(200, {"needed": setup_needed()})
        dl = re.fullmatch(r"/dl/([0-9a-f]{40}|[0-9a-f]{64})(?:/(\d+))?", path)
        user = self.authed() or (dl and dl_token_user(urllib.parse.parse_qs(url.query).get("t", [""])[0], dl[1]))
        if not user:
            return self.reply(401, {"error": "login"})
        self._user = user
        admin = is_admin(user)
        if path == "/api/me":
            return self.reply(200, {"user": user, "tag": tag_for(user), "admin": admin})
        if path == "/api/zips":
            if not admin:
                return self.reply(403, {"error": "Admins only"})
            count, size = zip_storage()
            return self.reply(200, {"count": count, "bytes": size})
        if path == "/api/search":
            return self.reply(200, {"configured": load_search_settings()["configured"], "categories": SEARCH_CATEGORIES})
        if path == "/api/search/plugins":
            if not admin:
                return self.reply(403, {"error": "Admins only"})
            configured, plugins = search_plugins()
            return self.reply(200, {"configured": configured, "plugins": plugins})
        m = re.fullmatch(r"/api/search/([0-9a-f]{16})", path)
        if m:
            job = self.my_search(user, m[1])
            if not job:
                return self.reply(404, {"error": "That search has ended"})
            poll_search(job)
            try:
                offset = max(0, int(urllib.parse.parse_qs(url.query).get("offset", ["0"])[0]))
            except ValueError:
                offset = 0
            with job["lock"]:  # a snapshot, in case two polls of one search overlap
                out = {"status": job["status"], "total": len(job["results"]), "results": job["results"][offset:]}
            return self.reply(200, out)
        if path == "/api/push":
            return self.reply(200, {"available": vapid_key is not None, "key": vapid_public() if vapid_key else ""})
        if path == "/api/users":
            if not admin:
                return self.reply(403, {"error": "Admins only"})
            users = load_users()["users"]
            return self.reply(200, [{"user": u, "admin": bool(users[u].get("admin"))} for u in sorted(users)])
        if path == "/api/torrents":
            keep = ("hash", "name", "progress", "state", "size", "dlspeed", "eta", "added_on", "tags")
            data = load_users()
            return self.reply(200, [dict({k: t.get(k) for k in keep}, downloaded=t.get("completed", 0),
                                         kind="folder" if os.path.isdir(t.get("content_path") or "") else "file",
                                         token=dl_token(user, t["hash"], data),
                                         zip=zip_status(t["hash"]) if t.get("progress", 0) >= 1
                                         and os.path.isdir(t.get("content_path") or "") else None)
                                    for t in torrents() if admin or is_mine(user, t)])
        m = re.fullmatch(r"/api/files/([0-9a-f]{40}|[0-9a-f]{64})", path)
        if m:
            if not self.owned(user, m[1]):
                return self.reply(404, {"error": "no such torrent"})
            return self.reply(200, [{"index": f.get("index", i), "name": f["name"], "size": f["size"],
                                     "progress": f["progress"]} for i, f in enumerate(files(m[1]))])
        if dl:
            t = self.owned(user, dl[1])
            if not t:
                return self.reply(404, {"error": "no such torrent"})
            return self.download(t) if dl[2] is None else self.download_one(t, int(dl[2]))
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        # A custom header forces a CORS preflight, so other sites (even same-site *.usbx.me apps) can't post.
        if self.headers.get("X-Torrdo") != "1":
            return self.reply(403, {"error": "missing X-Torrdo header"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            self.close_connection = True  # the body stays unread
            return self.reply(413 if length > 0 else 400, {"error": "too large" if length > 0 else "bad Content-Length"})
        body = self.rfile.read(length)
        try:
            req = json.loads(body) if path != "/api/add" else {}
        except ValueError:
            req = {}
        if not isinstance(req, dict):
            req = {}
        text = lambda k: req.get(k) if isinstance(req.get(k), str) else ""
        name = text("username").strip().lower()  # iOS likes to capitalise the first letter
        if path == "/login":
            safe_name = name if USER_RE.fullmatch(name) else "-"
            if not USER_RE.fullmatch(name) or not check_login(name, text("password")):
                log.info("login failed user=%s", safe_name)
                return self.reply(401, {"error": "Wrong username or password"})
            self.session_reply(name)
            if self._status == 200:
                log.info("login ok user=%s", name)
            else:
                log.info("login failed user=%s", name)
            return
        if path == "/setup":
            err = run_setup(text("code"), name, text("password"))
            return self.reply(err[0], {"error": err[1]}) if err else self.session_reply(name)
        if path == "/logout":
            self._user = self.authed()
            log.info("logout user=%s", self._user or "-")
            cookie = "torrdo=; Max-Age=0; HttpOnly; Secure; SameSite=Strict"
            return self.reply(200, {"ok": True}, headers=[("Set-Cookie", cookie)])
        user = self.authed()
        if not user:
            return self.reply(401, {"error": "login"})
        self._user = user
        if path.startswith("/api/users"):
            return self.manage_users(user, path, req, name, text("password"))
        if path.startswith("/api/search/"):
            return self.manage_search(user, path, req)
        if path.startswith("/api/push/"):
            return self.manage_push(user, path, req)
        if path == "/api/zips/clear":
            if not is_admin(user):
                return self.reply(403, {"error": "Admins only"})
            return self.reply(200, {"ok": True, "freed": clear_zips()})
        if path in ("/api/pause", "/api/resume", "/api/delete", "/api/zip"):
            h = text("hash")
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", h):
                return self.reply(400, {"error": "expected {\"hash\": ...}"})
            t = self.owned(user, h)
            if not t:
                return self.reply(404, {"error": "no such torrent"})
            if path == "/api/zip":
                if t["progress"] < 1 or not os.path.isdir(t.get("content_path") or ""):
                    return self.reply(409, {"error": "Only finished folders can be zipped"})
                return self.reply(200, start_zip(h, t["content_path"]))
            if path == "/api/delete":
                qbit_form("torrents/delete", hashes=h, deleteFiles="true" if req.get("deleteFiles") is True else "false")
                drop_zip(h)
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

    def my_search(self, user, sid):
        with search_lock:
            job = searches.get(sid)
        if job and time.monotonic() - job["seen"] > SEARCH_TTL:
            drop_search(sid)
            return None
        return job if job and job["user"] == user else None

    def manage_search(self, user, path, req):
        if path == "/api/search/plugins":
            if not is_admin(user):
                return self.reply(403, {"error": "Admins only"})
            names = {p["name"] for p in search_plugins()[1]}
            enabled = req.get("enabled")
            if not isinstance(enabled, list) or not all(isinstance(n, str) and n in names for n in enabled):
                return self.reply(400, {"error": "expected {\"enabled\": [plugin names]}"})
            save_search_settings({"configured": True, "enabled": sorted(set(enabled)), "known": sorted(names)})
            log.info("search sources saved by user=%s on=%d of %d", user, len(set(enabled)), len(names))
            return self.reply(200, {"ok": True})
        if path == "/api/search/start":
            query = req.get("query").strip() if isinstance(req.get("query"), str) else ""
            category = req.get("category") if req.get("category") in SEARCH_CATEGORIES else "all"
            if not query:
                return self.reply(400, {"error": "Type something to search for"})
            if len(query) > 200:
                return self.reply(400, {"error": "Searches can be up to 200 characters"})
            try:
                return self.reply(200, {"id": start_search(user, query, category)})
            except SearchError as e:
                return self.reply(409, {"error": str(e)})
        sid = req.get("id") if isinstance(req.get("id"), str) else ""
        job = self.my_search(user, sid)
        if path == "/api/search/stop":
            if job:
                drop_search(sid)
            return self.reply(200, {"ok": True})
        if path == "/api/search/add":
            i = req.get("index")
            if not job:
                return self.reply(404, {"error": "That search has ended. Search again."})
            with job["lock"]:
                url = job["urls"][i] if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(job["urls"]) else None
            if url is None:
                return self.reply(400, {"error": "expected {\"id\": ..., \"index\": n}"})
            form = multipart([("urls", None, url.encode()), ("tags", None, tag_for(user).encode())])
            if qbit("torrents/add", form[0], {"Content-Type": form[1]}).strip() == b"Fails.":
                return self.reply(400, {"error": "qBittorrent could not add that"})
            log.info("search add user=%s", user)
            return self.reply(200, {"ok": True})
        return self.reply(404, {"error": "not found"})

    def manage_push(self, user, path, req):
        if path == "/api/push/unsubscribe":
            if isinstance(req.get("endpoint"), str):
                push_unsubscribe(user, req["endpoint"])
            return self.reply(200, {"ok": True})
        if vapid_key is None:
            return self.reply(503, {"error": "Notifications aren't set up on this server"})
        if path == "/api/push/subscribe":
            if not valid_subscription(req):
                return self.reply(400, {"error": "Not a push subscription this server can use"})
            push_subscribe(user, req)
            return self.reply(200, {"ok": True})
        if path == "/api/push/test":
            return self.reply(200, {"ok": True, "sent": send_push(user, "Test notification", "Notifications work", "test")})
        return self.reply(404, {"error": "not found"})

    def manage_users(self, me, path, req, name, password):
        if not is_admin(me):
            return self.reply(403, {"error": "Admins only"})
        try:
            if path == "/api/users":
                set_password(name, password, admin=req.get("admin") is True, exists=False)
            elif path == "/api/users/password":
                set_password(name, password, exists=True)
            elif path == "/api/users/delete":
                if name == me:
                    raise ValueError("You can't delete yourself")
                try:
                    delete_user(name)
                except ValueError:
                    raise KeyError(name)
            else:
                return self.reply(404, {"error": "not found"})
        except KeyError:
            return self.reply(404, {"error": "No such user"})
        except ValueError as e:
            return self.reply(400, {"error": str(e)})
        self.reply(200, {"ok": True})

    def download(self, t):
        if t["progress"] < 1:
            return self.reply(409, {"error": "not finished yet"})
        p = t["content_path"]
        if os.path.isdir(p):
            zp = prepared_zip(t["hash"], p)
            if zp:
                try:
                    # Mark it used via the manifest: touching the zip itself would change its ETag and
                    # Last-Modified, and Safari would then restart the download instead of resuming.
                    os.utime(zip_paths(t["hash"])[1])
                    return self.send_file(zp, os.path.basename(p) + ".zip")
                except FileNotFoundError:  # cleared just now: stream instead
                    pass
            return self.send_zip(p)
        if os.path.isfile(p):
            return self.send_file(p)
        self.reply(404, {"error": "files not found on disk"})

    def download_one(self, t, index):
        f = next((f for i, f in enumerate(files(t["hash"])) if f.get("index", i) == index), None)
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

    def send_file(self, p, name=None):
        # Open first: a prepared zip cleared after this still sends in full from the open file.
        with open(p, "rb") as f:
            return self.send_open_file(f, name or os.path.basename(p))

    def send_open_file(self, f, name):
        st = os.fstat(f.fileno())
        size = st.st_size
        # Validators: Safari only resumes a broken download when it can tell the file hasn't changed.
        etag = '"%x-%x"' % (size, int(st.st_mtime))
        modified = email.utils.formatdate(st.st_mtime, usegmt=True)
        start, end, code = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        if_range = self.headers.get("If-Range")
        if if_range and if_range.strip() not in (etag, modified):
            m = None  # the file changed since the client's copy: send all of it
        if m and (m[1] or m[2]):
            if m[1]:
                start = int(m[1])
                end = min(int(m[2]), size - 1) if m[2] else size - 1
            else:
                start = max(0, size - int(m[2]))
            if start > end:
                return self.reply(416, b"", "text/plain", [("Content-Range", "bytes */%d" % size)])
            code = 206
        total = end - start + 1
        self._bytes_total = total
        self.send_response(code)
        # Always a generic type: with a real one (video/mp4, ...) iOS opens its full-screen viewer instead of saving.
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(total))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", modified)
        self.send_header("Content-Disposition", disposition(name))
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        f.seek(start)
        left = total
        while left > 0:
            chunk = f.read(min(CHUNK, left))
            if not chunk:
                break
            self.wfile.write(chunk)
            self._bytes_sent += len(chunk)
            left -= len(chunk)

    def send_zip(self, folder):
        # Streamed and uncompressed (media is already compressed): no temp file, but no size, so no
        # progress bar or resume on the client.
        self._bytes_total = None
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", disposition(os.path.basename(folder) + ".zip"))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def _count(n):
            self._bytes_sent += n

        with zipfile.ZipFile(_CountingWriter(self.wfile, _count), "w", zipfile.ZIP_STORED, strict_timestamps=False) as zf:
            for full, arc in folder_files(folder):
                zf.write(full, arc)


# --- prepared zips: folders zipped to disk first, so the download has a size and can resume ---
# Files: ZIP_DIR/<hash>.zip, <hash>.json (what it was built from), <hash>.zip.part while building.
zip_jobs = {}  # hash -> {"state": "queued"|"building"|"failed", "done", "total", "error"}
zip_lock = threading.Lock()
zip_queue = queue.Queue()
zip_worker = None


def folder_files(folder):
    """[(full path, name inside the zip)] of the folder's regular files, in a stable order."""
    root, out = os.path.dirname(folder), []
    for d, dirs, names in os.walk(folder):
        dirs.sort()
        for n in sorted(names):
            full = os.path.join(d, n)
            # Skip symlinks: libtorrent turns ones pointing outside the torrent into self-loops that can't be read.
            if not os.path.islink(full) and os.path.isfile(full):
                out.append((full, os.path.relpath(full, root)))
    return out


def folder_signature(entries):
    """Changes when files are added, removed, resized or rewritten."""
    sts = [os.stat(full) for full, _ in entries]
    return [len(sts), sum(st.st_size for st in sts), max((int(st.st_mtime) for st in sts), default=0)]


def zip_paths(h):
    base = os.path.join(ZIP_DIR, h)
    return base + ".zip", base + ".json", base + ".zip.part"


def remove_zip(h):
    for p in zip_paths(h):
        try:
            os.unlink(p)
        except FileNotFoundError:
            pass


def prepared_zip(h, folder):
    """Path of a ready zip still matching the folder, else None (a stale one is deleted)."""
    zp, manifest, _ = zip_paths(h)
    try:
        with open(manifest) as f:
            built = json.load(f)
    except (FileNotFoundError, ValueError):
        return None
    try:
        sig = folder_signature(folder_files(folder))
    except OSError:  # a file vanished mid-walk: treat as changed
        sig = None
    if not os.path.isfile(zp) or built.get("folder") != folder or built.get("sig") != sig:
        with zip_lock:
            job = zip_jobs.get(h)
            if not (job and job["state"] in ("queued", "building")):  # never under a running rebuild
                remove_zip(h)
        return None
    return zp


def zip_status(h):
    """The `zip` object for api/torrents (cheap: no folder walk)."""
    with zip_lock:
        job = zip_jobs.get(h)
        if job:
            return public(job)
    try:
        size = os.path.getsize(zip_paths(h)[0])
    except OSError:
        return {"state": "none", "done": 0, "total": 0}
    return {"state": "ready", "done": size, "total": size}


def public(job):
    return {k: v for k, v in job.items() if k != "cancel"}


def start_zip(h, folder):
    """Queue a build unless one is queued, running or already ready. Returns the zip status."""
    global zip_worker
    with zip_lock:
        job = zip_jobs.get(h)
        if job and job["state"] in ("queued", "building") and not job.get("cancel"):
            return public(job)
    if prepared_zip(h, folder):
        return zip_status(h)
    with zip_lock:
        job = zip_jobs.get(h)
        if job and job["state"] in ("queued", "building"):
            if job["state"] == "queued":
                job.pop("cancel", None)  # removed and re-added before the worker got to it: build after all
            return public(job)
        zip_jobs[h] = {"state": "queued", "done": 0, "total": 0}
        zip_queue.put((h, folder))
        log.info("zip %s queued", h)
        if zip_worker is None or not zip_worker.is_alive():
            zip_worker = threading.Thread(target=zip_loop, daemon=True)
            zip_worker.start()
        return public(zip_jobs[h])


def drop_zip(h):
    """The torrent is gone: cancel a queued or running build and delete its files."""
    with zip_lock:
        job = zip_jobs.get(h)
        if job and job["state"] in ("queued", "building"):
            job["cancel"] = True  # the worker stops and cleans up
            return
        zip_jobs.pop(h, None)
        remove_zip(h)


class ZipCancelled(Exception):
    pass


def zip_loop():
    while True:
        h, folder = zip_queue.get()
        try:
            build_zip(h, folder)
            with zip_lock:
                cancelled = zip_jobs.pop(h, {}).get("cancel")
                if cancelled:  # removed right after it finished
                    remove_zip(h)
            if not cancelled:
                notify_zip_ready(h)
        except ZipCancelled:
            with zip_lock:
                zip_jobs.pop(h, None)
                remove_zip(h)
        except Exception as e:  # report every failure on the card; keep the worker alive
            if isinstance(e, OSError) and e.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
                msg = "Not enough disk space on the server"
            else:
                msg = str(e) if isinstance(e, ZipError) else "Couldn't build the zip: %s" % e
            with zip_lock:  # one block, so a removal arriving now can't be overwritten by "failed"
                remove_zip(h)
                if zip_jobs.get(h, {}).get("cancel"):  # torrent removed (maybe with its files) mid-build
                    zip_jobs.pop(h, None)
                    continue
                zip_jobs[h] = {"state": "failed", "done": 0, "total": 0, "error": msg}
            log.info("zip %s failed: %s", h, e)


class ZipError(Exception):
    pass


def build_zip(h, folder):
    t0 = time.monotonic()

    def check_cancel():
        if zip_jobs[h].get("cancel"):
            raise ZipCancelled()

    with zip_lock:
        check_cancel()
    os.makedirs(ZIP_DIR, exist_ok=True)
    sweep_zips()
    if not os.path.isdir(folder):
        raise ZipError("The folder is no longer on the server")
    entries = folder_files(folder)
    sig = folder_signature(entries)
    total = sig[1]
    if shutil.disk_usage(ZIP_DIR).free < total + ZIP_SPARE:
        raise ZipError("Not enough disk space on the server")
    zp, manifest, part = zip_paths(h)
    with zip_lock:
        check_cancel()
        zip_jobs[h].update(state="building", done=0, total=total)
    log.info("zip %s started size=%d", h, total)
    done = 0
    with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as zf:
        for full, arc in entries:
            info = zipfile.ZipInfo.from_file(full, arc, strict_timestamps=False)
            info.compress_type = zipfile.ZIP_STORED
            with open(full, "rb") as src, zf.open(info, "w") as dst:
                while True:
                    chunk = src.read(CHUNK)
                    if not chunk:
                        break
                    dst.write(chunk)
                    done += len(chunk)
                    with zip_lock:
                        check_cancel()
                        zip_jobs[h]["done"] = done
    with zip_lock:  # publish atomically, unless the torrent was removed meanwhile
        check_cancel()
        with open(manifest, "w") as f:
            json.dump({"folder": folder, "sig": sig}, f)
        os.replace(part, zp)
    log.info("zip %s finished size=%d seconds=%.2f", h, os.path.getsize(zp), time.monotonic() - t0)


def zip_storage():
    """(number of prepared zips, bytes they take) in ZIP_DIR."""
    try:
        names = os.listdir(ZIP_DIR)
    except FileNotFoundError:
        return 0, 0
    count = total = 0
    for n in names:
        if n.endswith((".zip", ".part")):
            try:
                total += os.path.getsize(os.path.join(ZIP_DIR, n))
            except OSError:  # removed meanwhile
                continue
            count += n.endswith(".zip")
    return count, total


def clear_zips():
    """Admin cleanup: delete every prepared zip that isn't queued or building. Returns bytes freed."""
    before = zip_storage()[1]
    with zip_lock:  # held throughout, so no build can start between the check and the delete
        busy = {h for h, j in zip_jobs.items() if j["state"] in ("queued", "building")}
        for h in [h for h, j in zip_jobs.items() if j["state"] == "failed"]:
            del zip_jobs[h]
        try:
            names = os.listdir(ZIP_DIR)
        except FileNotFoundError:
            names = []
        targets = {n.split(".")[0] for n in names} - busy
        for h in targets:
            remove_zip(h)
    freed = max(0, before - zip_storage()[1])
    log.info("zips cleared count=%d freed=%d", len(targets), freed)
    return freed


def sweep_zips():
    """Delete zips not downloaded within ZIP_TTL, and leftovers of builds cut short by a restart."""
    now = time.time()
    with zip_lock:
        busy = {h for h, j in zip_jobs.items() if j["state"] in ("queued", "building")}
        try:
            names = os.listdir(ZIP_DIR)
        except FileNotFoundError:
            return
        swept = set()
        for n in names:
            h = n.split(".")[0]
            if h in busy or h in swept:
                continue
            try:  # last download time lives on the manifest (see Handler.download)
                old = n.endswith(".json") and now - os.path.getmtime(os.path.join(ZIP_DIR, n)) > ZIP_TTL
            except OSError:
                continue
            if n.endswith(".part") or old:
                remove_zip(h)
                swept.add(h)
    if swept:
        log.info("zips swept count=%d", len(swept))


def sweep_loop():
    while True:
        try:
            sweep_searches()  # searches whose app was closed mid-way
            sweep_zips()
        except OSError as e:  # keep sweeping next hour
            log.warning("zip sweep failed: %s", e)
        time.sleep(3600)


# --- web push (RFC 8030/8291/8292): needs the optional `cryptography` package; without it push is simply off ---
try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
except ImportError:
    ec = None

DATA_DIR = os.path.dirname(os.path.abspath(USERS_FILE))
VAPID_FILE = os.path.join(DATA_DIR, "vapid.pem")
PUSH_FILE = os.path.join(DATA_DIR, "push.json")
PUSH_SUBJECT = os.environ.get("PUSH_SUBJECT", "mailto:torrdo@users.noreply.github.com")  # push services want a contact
PUSH_HOSTS = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")
PUSH_MAX_DEVICES = 10
WATCH_SECONDS = 30
push_lock = threading.Lock()
vapid_key = None


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def init_push():
    """Load or create the VAPID key; True when push is available."""
    global vapid_key
    if ec is None:
        return False
    with push_lock:
        if vapid_key is None:
            try:
                with open(VAPID_FILE, "rb") as f:
                    vapid_key = serialization.load_pem_private_key(f.read(), None)
            except FileNotFoundError:
                key = ec.generate_private_key(ec.SECP256R1())
                fd = os.open(VAPID_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
                vapid_key = key
                log.info("push: created %s", VAPID_FILE)
    return True


def vapid_public():
    return b64u(vapid_key.public_key().public_bytes(serialization.Encoding.X962,
                                                    serialization.PublicFormat.UncompressedPoint))


def push_allowed(endpoint):
    """Only send to the known browser push services, so a subscription can't make the server post elsewhere."""
    if not re.fullmatch(r"[\x21-\x7e]{1,1024}", endpoint):  # printable ASCII, no spaces or control characters
        return False
    u = urllib.parse.urlsplit(endpoint)
    try:
        port = u.port
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return (u.scheme == "https" and "@" not in u.netloc and port in (None, 443)
            and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS))


def valid_subscription(sub):
    try:
        keys = sub["keys"]
        if not (isinstance(sub["endpoint"], str) and push_allowed(sub["endpoint"]) and len(unb64u(keys["auth"])) == 16
                and len(unb64u(keys["p256dh"])) == 65):
            return False
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(keys["p256dh"]))  # a real P-256 point
        return True
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # a redirect from a push service is an error, never followed


push_opener = urllib.request.build_opener(_NoRedirect)


@contextlib.contextmanager
def editing_push():
    with push_lock, open(PUSH_FILE + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # the CLI's deluser edits it too
        try:
            with open(PUSH_FILE) as f:
                data = json.load(f)
        except FileNotFoundError:
            data = {}
        yield data
        fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=".push-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            os.replace(tmp, PUSH_FILE)
        except BaseException:
            os.unlink(tmp)
            raise


def push_subscribe(user, sub):
    sub = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["keys"]["p256dh"], "auth": sub["keys"]["auth"]}}
    with editing_push() as data:
        for u in list(data):  # one device, one user: the last one to subscribe it
            data[u] = [s for s in data[u] if s["endpoint"] != sub["endpoint"]]
            if not data[u]:
                del data[u]
        data[user] = (data.get(user, []) + [sub])[-PUSH_MAX_DEVICES:]


def push_unsubscribe(user, endpoint=None):
    """Forget one device of the user, or all of them (endpoint None)."""
    with editing_push() as data:
        keep = [s for s in data.get(user, []) if endpoint is not None and s["endpoint"] != endpoint]
        if keep:
            data[user] = keep
        else:
            data.pop(user, None)


def encrypt_push(sub, payload):
    """aes128gcm content encoding for one subscription (RFC 8291)."""
    ua_pub, auth = unb64u(sub["keys"]["p256dh"]), unb64u(sub["keys"]["auth"])
    key = ec.generate_private_key(ec.SECP256R1())
    as_pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    hkdf = lambda salt, info, n, ikm: HKDF(hashes.SHA256(), n, salt, info).derive(ikm)
    ikm = hkdf(auth, b"WebPush: info\0" + ua_pub + as_pub, 32, shared)
    salt = os.urandom(16)
    cek = hkdf(salt, b"Content-Encoding: aes128gcm\0", 16, ikm)
    nonce = hkdf(salt, b"Content-Encoding: nonce\0", 12, ikm)
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_pub)]) + as_pub + AESGCM(cek).encrypt(nonce, payload + b"\2", None)


def vapid_header(endpoint):
    u = urllib.parse.urlsplit(endpoint)
    claims = {"aud": "%s://%s" % (u.scheme, u.netloc), "exp": int(time.time()) + 12 * 3600, "sub": PUSH_SUBJECT}
    signing = b64u(b'{"typ":"JWT","alg":"ES256"}') + "." + b64u(json.dumps(claims, separators=(",", ":")).encode())
    r, s = decode_dss_signature(vapid_key.sign(signing.encode(), ec.ECDSA(hashes.SHA256())))
    return "vapid t=%s.%s, k=%s" % (signing, b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big")), vapid_public())


def send_push(user, title, body, tag):
    """Send to every device of the user; drops devices the push service says are gone. Returns how many took it."""
    if vapid_key is None or user not in load_users()["users"]:
        return 0
    with push_lock:
        try:
            with open(PUSH_FILE) as f:
                subs = json.load(f).get(user, [])
        except FileNotFoundError:
            subs = []
    payload = json.dumps({"title": title, "body": body[:300], "tag": tag}).encode()  # stays in one 4 KB record
    sent = 0
    for sub in subs:
        if not push_allowed(sub["endpoint"]):
            continue
        try:  # one bad device must not stop the others
            r = urllib.request.Request(sub["endpoint"], encrypt_push(sub, payload), method="POST", headers={
                "Authorization": vapid_header(sub["endpoint"]), "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream", "TTL": "86400", "Urgency": "normal"})
            with push_opener.open(r, timeout=15):
                sent += 1
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (404, 410):
                log.info("push: dropping expired device of user=%s", user)
                push_unsubscribe(user, sub["endpoint"])
            else:
                log.warning("push user=%s status=%d", user, e.code)
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            log.warning("push user=%s error=%s", user, getattr(e, "reason", e))
    log.info("push user=%s tag=%s sent=%d/%d", user, tag, sent, len(subs))
    return sent


def owners(t):
    users = load_users()["users"]
    return list(dict.fromkeys(u for u in (x.strip()[len("torrdo-"):] for x in (t.get("tags") or "").split(",")
                                          if x.strip().startswith("torrdo-")) if u in users))


def notify(t, title, tag):
    """Tell the torrent's owners, off the calling thread (push services can be slow)."""
    for u in owners(t):
        threading.Thread(target=send_push, args=(u, title, t.get("name") or "", tag), daemon=True).start()


def notify_zip_ready(h):
    try:
        for t in torrents(h):
            notify(t, "Zip ready", "zip-" + h)
    except Exception as e:  # never let a notification break the zip worker
        log.warning("push: zip notice for %s failed: %s", h, e)


def watch_finished(done):
    """One poll: notify for torrents that finished since the last one. `done` is the set of finished hashes,
    None on the first poll (which only records them, so a restart doesn't re-announce everything)."""
    ts = torrents()
    now = {t["hash"] for t in ts if t.get("progress", 0) >= 1}
    if done is not None:
        for t in ts:
            if t["hash"] in now - done:
                notify(t, "Downloaded", "done-" + t["hash"])
    return now


def watch_loop():
    done = None
    while True:
        try:
            done = watch_finished(done)
        except Exception as e:  # qBittorrent down or restarting: try again next round
            log.debug("push watch: %s", e)
        time.sleep(WATCH_SECONDS)


# --- search: runs qBittorrent's own search plugins; the admin picks which ones torr.do offers (search.json) ---
SEARCH_FILE = os.path.join(DATA_DIR, "search.json")
SEARCH_CATEGORIES = ("all", "movies", "tv", "music", "games", "software", "books", "anime")
ADULT_RE = re.compile(r"porn|xxx|adult|sukebei|hentai", re.IGNORECASE)  # proposed off on first setup
SEARCH_TTL = 600  # a search nobody has polled for this long is stopped and forgotten
SEARCH_MAX_RESULTS = 500
searches = {}  # our id -> {"qid", "user", "results", "urls", "status", "seen", "lock"}; result URLs never leave the server
search_lock = threading.Lock()
search_start_lock = threading.Lock()  # so two starts at once can't leave a user with two running searches


class SearchError(Exception):
    """A search problem worth showing the user as is."""


def load_search_settings():
    try:
        with open(SEARCH_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"configured": False, "enabled": [], "known": []}


def save_search_settings(data):
    fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=".search-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, SEARCH_FILE)
    except BaseException:
        os.unlink(tmp)
        raise


def search_plugins():
    """qBittorrent's plugins, each with whether torr.do offers it. Before setup, all but adult-looking ones are
    proposed on; after setup, plugins installed since arrive off and marked new."""
    s = load_search_settings()
    out = []
    for p in json.loads(qbit("search/plugins")):
        name, label = p.get("name", ""), p.get("fullName") or p.get("name", "")
        new = s["configured"] and name not in s["known"]
        on = (name in s["enabled"]) if s["configured"] else not ADULT_RE.search(name + " " + label)
        out.append({"name": name, "label": label, "on": on and not new, "new": new,
                    "available": bool(p.get("enabled", True)),
                    "categories": [c.get("id") if isinstance(c, dict) else c for c in p.get("supportedCategories") or []]})
    return s["configured"], out


def drop_search(sid):
    """Forget a search and free its slot in qBittorrent (it runs only a few searches at once)."""
    with search_lock:
        job = searches.pop(sid, None)
    if job:
        for action in ("search/stop", "search/delete"):
            try:
                qbit_form(action, id=job["qid"])
            except Exception as e:  # already finished or qBittorrent restarted: nothing left to free
                log.debug("%s %s: %s", action, job["qid"], e)


def sweep_searches(user=None):
    """Drop searches left unpolled for SEARCH_TTL, and all of `user`'s (one search per user at a time)."""
    now = time.monotonic()
    with search_lock:
        old = [sid for sid, j in searches.items() if now - j["seen"] > SEARCH_TTL or j["user"] == user]
    for sid in old:
        drop_search(sid)


def start_search(user, query, category):
    configured, plugins = search_plugins()
    if not configured:
        raise SearchError("Search isn't set up yet")
    names = [p["name"] for p in plugins if p["on"] and p["available"]]
    if not names:
        raise SearchError("No search sources are turned on")
    with search_start_lock:
        sweep_searches(user)
        try:
            qid = json.loads(qbit_form("search/start", pattern=query, plugins="|".join(names), category=category))["id"]
        except urllib.error.HTTPError as e:
            if e.code == 409:
                raise SearchError("Too many searches are running. Try again in a moment.")
            raise
        sid = secrets.token_hex(8)
        with search_lock:
            searches[sid] = {"qid": qid, "user": user, "results": [], "urls": [], "status": "Running",
                             "seen": time.monotonic(), "lock": threading.Lock()}
    log.info("search started user=%s plugins=%d", user, len(names))
    return sid


def site_host(url):
    try:
        return urllib.parse.urlsplit(url if isinstance(url, str) else "").hostname or ""
    except ValueError:
        return ""


def poll_search(job):
    """Fetch results qBittorrent found since the last poll; keeps their URLs server side."""
    with job["lock"]:
        job["seen"] = time.monotonic()
        if job["status"] != "Running":
            return
        try:
            data = json.loads(qbit("search/results?id=%d&offset=%d&limit=%d" % (
                job["qid"], len(job["results"]) + job.get("skipped", 0), SEARCH_MAX_RESULTS)))
        except urllib.error.HTTPError as e:
            if e.code not in (404, 409):
                raise
            job["status"] = "Stopped"  # qBittorrent forgot it (restart) or dropped it
            return
        for r in data.get("results", []):
            url = r.get("fileUrl") if isinstance(r.get("fileUrl"), str) else ""
            if len(job["results"]) >= SEARCH_MAX_RESULTS or not re.match(r"(magnet:|https?://)", url, re.IGNORECASE):
                job["skipped"] = job.get("skipped", 0) + 1
                continue
            job["urls"].append(url)
            job["results"].append({
                "i": len(job["results"]), "name": str(r.get("fileName") or ""),  # qBittorrent uses -1 for unknown
                "size": max(0, r.get("fileSize") or 0), "seeders": max(0, r.get("nbSeeders") or 0),
                "leechers": max(0, r.get("nbLeechers") or 0),
                "source": str(r.get("engineName") or site_host(r.get("siteUrl")))})
        job["status"] = "Stopped" if len(job["results"]) >= SEARCH_MAX_RESULTS else data.get("status", "Stopped")


def make_server(host=HOST, port=PORT):
    httpd = ThreadingHTTPServer((host, port), Handler)
    if TLS_CERT:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(TLS_CERT, TLS_KEY)
        # Handshake happens in the request thread, so one slow client can't stall accept().
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    return httpd


def cli(args):
    """python3 server.py adduser|passwd|deluser|admin|unadmin <name>  /  users"""
    import getpass
    if args[:1] == ["users"] and len(args) == 1:
        users = load_users()["users"]
        print("\n".join(u + (" (admin)" if users[u].get("admin") else "") for u in sorted(users)) or "(no users)")
    elif args[:1] in (["adduser"], ["passwd"]) and len(args) == 2:
        if not USER_RE.fullmatch(args[1]):
            sys.exit("usernames are 1-32 characters of a-z, 0-9, _ and -")
        exists = args[1] in load_users()["users"]
        if exists != (args[0] == "passwd"):
            sys.exit("%s: user %s" % (args[1], "already exists (use passwd)" if exists else "doesn't exist (use adduser)"))
        pw = getpass.getpass("Password for %s: " % args[1])
        if pw != getpass.getpass("Again: "):
            sys.exit("passwords don't match")
        set_password(args[1], pw, exists=args[0] == "passwd")  # re-checked under the lock
        print("saved %s in %s" % (args[1], USERS_FILE))
    elif args[:1] == ["deluser"] and len(args) == 2:
        delete_user(args[1])
        print("deleted " + args[1])
    elif args[:1] in (["admin"], ["unadmin"]) and len(args) == 2:
        set_admin(args[1], args[0] == "admin")
        print("%s is now %s" % (args[1], "an admin" if args[0] == "admin" else "a regular user"))
    else:
        sys.exit("usage: server.py [adduser <name> | passwd <name> | deluser <name> | admin <name> | unadmin <name> | users]")


if __name__ == "__main__" and len(sys.argv) > 1:
    try:
        cli(sys.argv[1:])
    except ValueError as e:
        sys.exit(str(e))
elif __name__ == "__main__":
    httpd = make_server()
    threading.Thread(target=sweep_loop, daemon=True).start()  # old zips, and leftovers of builds cut short by a restart
    setup_needed()  # prints the setup code on a fresh install
    if init_push():
        threading.Thread(target=watch_loop, daemon=True).start()
    else:
        log.info("push notifications off: install the cryptography package to turn them on")
    log.info("torr.do on %s://%s:%d", "https" if TLS_CERT else "http", HOST, PORT)
    httpd.serve_forever()
