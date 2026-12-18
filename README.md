# torr.do

A small web app (PWA) for your iPhone's home screen. Add torrents to a remote qBittorrent instance and download
finished ones to the phone: single files as they are, folders as a `.zip`.

torr.do is one Python file using only the standard library (Python 3.8+), with nothing to install. It runs on the
same machine as qBittorrent (a seedbox, home server, NAS or VPS), talks to qBittorrent's Web UI over localhost, and
sends finished files straight from qBittorrent's download folder. qBittorrent's credentials stay on the server and
never reach the phone.

<p align="center">
  <img src="docs/screenshot-list.png" width="250" alt="Torrent list with total download speed graph and filters">
  <img src="docs/screenshot-details.png" width="250" alt="Folder details in dark mode, with Prepare zip and per-file Save buttons">
  <img src="docs/screenshot-search.png" width="250" alt="Search results from qBittorrent's search plugins">
</p>

## Features

- **Multiple users.** Each person has their own login and only sees the torrents they added. Admins see everything
  and manage users from the app.
- **Add torrents** from magnet links, `.torrent` URLs or `.torrent` files.
- **Search** through qBittorrent's own search plugins, with category filters. Admins choose which plugins are offered.
- **Download to the phone.** Single files are sent straight from disk and can resume. Folders are zipped on the server
  first (no compression, with progress), then downloaded like a file.
- **Manage torrents:** pause, resume, or remove them, keeping or deleting their files.
- **Live overview:** total download speed with a short graph, and filters for downloading and finished torrents.
- **Push notifications** when a torrent or a folder zip is ready (optional).
- **Light and dark mode**, following the phone's setting.
- Works with qBittorrent 4.x and 5.x.

## Requirements

- The same machine as qBittorrent, as a user that can read qBittorrent's download folder. torr.do sends files from
  the paths qBittorrent reports, so it can't run on a different machine.
- Python 3.8 or later.
- qBittorrent 4.x or 5.x with its **Web UI** turned on (Tools → Options → Web UI), and its username and password.
- HTTPS in front of torr.do: logins use a `Secure` cookie, which Safari only keeps over HTTPS.

## Install

These steps are for a Linux server with systemd. On a shared seedbox without root, see
[Without root](#without-root-shared-seedboxes) for what changes.

1. Copy this repository to the server, e.g. `/opt/torrdo`, owned by the user that will run it.
2. Create `/opt/torrdo/.env`, then `chmod 600 /opt/torrdo/.env`:

   ```
   QBIT_URL=http://127.0.0.1:8080
   QBIT_USER=<qbittorrent username>
   QBIT_PASS=<qbittorrent password>
   HOST=127.0.0.1
   PORT=8787
   ```

   Use qBittorrent's Web UI port in `QBIT_URL`. Keep `HOST=127.0.0.1` behind a reverse proxy. All settings are listed
   under [Configuration](#configuration).
3. Put HTTPS in front of it. Pick one:
   - **A reverse proxy** (recommended). torr.do works at the root of a domain or under a sub-path such as `/torrdo/`.
     With Caddy, which gets the certificate for you:

     ```
     torrdo.example.com {
         reverse_proxy 127.0.0.1:8787 {
             flush_interval -1
         }
         request_body {
             max_size 10MB
         }
     }
     ```

     With nginx, inside your `server` block:

     ```nginx
     location /torrdo/ {
         proxy_pass http://127.0.0.1:8787/;
         proxy_http_version 1.1;
         proxy_set_header Host $host;
         proxy_buffering off;            # stream big downloads straight through
         proxy_max_temp_file_size 0;
         proxy_read_timeout 1h;
         client_max_body_size 10m;       # .torrent uploads
     }
     ```

   - **torr.do's own HTTPS.** Add `HOST=0.0.0.0`, `TLS_CERT=/path/to/fullchain.pem` and `TLS_KEY=/path/to/privkey.pem`
     to `.env` (e.g. from Let's Encrypt), and restart torr.do when the certificate renews. If your certificate comes
     as a `.p12`/`.pfx` file, convert it to PEM first (add `-legacy` if OpenSSL 3 complains):

     ```bash
     openssl pkcs12 -in cert.p12 -clcerts -nokeys -out /opt/torrdo/cert.pem
     ```

     ```bash
     openssl pkcs12 -in cert.p12 -nocerts -nodes -out /opt/torrdo/key.pem && chmod 600 /opt/torrdo/key.pem
     ```

4. Run it as a service. Create `/etc/systemd/system/torrdo.service`, replacing `<user>`:

   ```ini
   [Unit]
   Description=torr.do
   After=network-online.target

   [Service]
   User=<user>
   EnvironmentFile=/opt/torrdo/.env
   ExecStart=/usr/bin/python3 /opt/torrdo/server.py
   Restart=on-failure

   [Install]
   WantedBy=multi-user.target
   ```

   ```bash
   sudo systemctl daemon-reload && sudo systemctl enable --now torrdo
   ```

5. On its first start, torr.do prints a one-time **setup code** to its log:

   ```bash
   sudo journalctl -u torrdo | grep "setup code"
   ```

   Open torr.do's address, enter the code and choose the admin's username and password. Add everyone else from
   **Users** in the app.

### Without root (shared seedboxes)

Many seedboxes give you SSH but not root. torr.do still works:

- Put it in your home folder (e.g. `~/torrdo`) and pick a free port for `PORT`. Check nothing already listens on it
  with `ss -ltn | grep :<port>`.
- Find qBittorrent's Web UI port with `grep -i 'WebUI\\Port' ~/.config/qBittorrent/qBittorrent.conf`.
- Run it as a user service instead. Create `~/.config/systemd/user/torrdo.service`:

  ```ini
  [Unit]
  Description=torr.do

  [Service]
  EnvironmentFile=%h/torrdo/.env
  ExecStart=/usr/bin/python3 %h/torrdo/server.py
  Restart=on-failure

  [Install]
  WantedBy=default.target
  ```

  ```bash
  systemctl --user daemon-reload && systemctl --user enable --now torrdo
  ```

  Its log, including the setup code, is in `journalctl --user -u torrdo -f`.
- For HTTPS, use your provider's custom nginx proxy feature with the `location` block above, or torr.do's own HTTPS
  with a certificate you already have for your domain.

## Install on iPhone

Open the address in Safari, then tap Share → **Add to Home Screen**. The home-screen app keeps its own cookies, so you
log in once inside it.

## Users

Each user has a username and password, stored as salted PBKDF2 hashes in `users.json` next to `server.py`. A login
lasts 30 days. Wrong guesses are slowed to one per second. Changing a user's password or deleting them ends their
sessions.

Admins manage users from **Users** in the app. The same can be done over SSH, as the service's user, with changes
applying immediately:

```bash
python3 server.py adduser <name>    # asks for the password (8+ characters)
python3 server.py passwd <name>
python3 server.py deluser <name>
python3 server.py admin <name>      # or unadmin <name>
python3 server.py users             # list them
```

Every torrent a user adds is tagged `torrdo-<username>` in qBittorrent, so you can see who added what there too.

## Folder downloads

A folder is zipped on the server first (**Prepare zip** in its details), then saved like a file, with a size and
resume. Prepared zips live in `zips/` next to `server.py` (or the folder set in `TORRDO_ZIPS`) and take as much disk
as the folder itself. They are deleted after a day without downloads or when the torrent is removed, and admins can
clear them all at once.

## Notifications

torr.do can send push notifications when a torrent finishes (`Downloaded: <name>`) or a prepared zip is ready
(`Zip ready: <name>`). They go only to the torrent's owner, on each device they turned them on.

Turn them on per device from the account menu → **Notifications**. On iPhone and iPad this needs iOS/iPadOS 16.4 or
later, with the app opened from the Home Screen; notifications don't work in a Safari tab there.

On the server, notifications need HTTPS and the optional `cryptography` package:

```bash
python3 -m pip install --user cryptography
```

Or install your distro's `python3-cryptography` package, then restart torr.do. Without it, everything else works and
the **Notifications** switch is hidden.

The server creates `vapid.pem` (signing key) and `push.json` (subscriptions) next to `users.json`. Keep `vapid.pem` in
your backups: if it changes, every device must turn notifications off and on again.

## Search

The magnifier in the header searches with qBittorrent's search plugins. Everyone can search, but only the sources an
admin turned on are used.

**Setup (admin):** open Search, or the account menu → **Search sources**, choose which plugins torr.do offers, then
tap **Save**. All plugins start on except ones whose names look adult; plugins installed later start off and are
marked "New". These choices live in `search.json` next to `users.json`; qBittorrent's own plugin settings stay as
they are.

Plugins are installed and updated in qBittorrent's Web UI (Search tab → Search plugins), and qBittorrent needs Python 3
to run them. Plugins that need settings, such as an API key, are configured in their own config files. torr.do keeps
result links on the server, so keys inside them are never sent to the browser.

## Configuration

Set these in `.env`:

| Variable | Default | Meaning |
|---|---|---|
| `QBIT_URL` | `http://127.0.0.1:8080` | qBittorrent's Web UI address |
| `QBIT_USER`, `QBIT_PASS` | | qBittorrent's Web UI login |
| `HOST` | `127.0.0.1` | Address to listen on |
| `PORT` | `8787` | Port to listen on |
| `TLS_CERT`, `TLS_KEY` | | PEM certificate and key, to serve HTTPS directly |
| `TORRDO_USERS` | `users.json` next to `server.py` | User file; `vapid.pem`, `push.json` and `search.json` live beside it |
| `TORRDO_ZIPS` | `zips/` next to `server.py` | Where prepared folder zips are kept |
| `PUSH_SUBJECT` | a generic `mailto:` | Contact URL sent to push services; set to your own `mailto:` or `https:` URL |
| `LOG_LEVEL` | `info` | `debug` also logs static files, the torrent poll and every qBittorrent API call |

Logs go to stderr as `<ISO time> <LEVEL> <message>`, which systemd sends to the journal. Passwords, cookies and
download tokens are never logged.

## Development

```bash
python3 test_server.py
```

This runs the server against a fake qBittorrent and checks login, the torrent list, single-file and Range downloads,
the folder zip, and adding torrents. See [AGENTS.md](AGENTS.md) for the project layout and contribution workflow, and
[CHANGELOG.md](CHANGELOG.md) for what changed in each release.
