# torr.do

A small web app (PWA) you save to your iPhone's home screen. With it you can add torrents to a remote qBittorrent instance and download
finished ones to the phone: single files as they are, folders as a `.zip`.

It's one Python file using only the standard library (Python 3.8+), with nothing to install. It runs on the same
machine as qBittorrent (a seedbox, home server, NAS or VPS), talks to qBittorrent's Web UI over localhost, and sends
finished files straight from qBittorrent's download folder.

## How it works

- **Roles:** an **admin** sees and manages every torrent and, under **Users**, adds people, resets their passwords
  and removes them. A **regular user** only sees the torrents they added; the server refuses the rest.
- **Users:** each person has their own username and password, stored as salted PBKDF2 hashes in `users.json` next to
  `server.py`. A login lasts 30 days, in an HttpOnly cookie. Wrong guesses are slowed to one per second. Changing a
  user's password or deleting them ends their sessions. **Log out** expires the cookie on that device only.
- **Home:** every torrent a user adds is tagged `torrdo-<username>` in qBittorrent, by the server (so nobody can add
  under someone else's name). One screen shows them. The header has the title **torr.do** and, for admins only, a
  two-button switch: the admin's own username for their torrents, **admin** for everyone's. Regular users only ever
  see their own. A round avatar with the username's first letter opens **Users** (admins only) and **Log out**.
- **Speed:** a card shows the total download speed in large type, the number of active torrents, and a small graph of
  the speed over the last few minutes. The graph starts empty when the app opens and is kept in the page only.
- **Filters:** **All**, **Downloading** (not finished, including paused and errored) and **Ready** (finished), each
  with a count.
- **Torrents:** each one is a row with a colored square holding its first letter (the color comes from the torrent's
  hash, so it stays the same), the name, a progress bar and a state label: blue downloading, green ready, amber
  paused, red error, pink fetching info. Finished torrents have a **Save** button, folders a button that opens their
  details.
- **Details:** tapping a row opens a sheet with the files (each with its own **Save**), the folder zip (**Prepare
  zip** with progress, then **Save zip**), **Pause**/**Resume** and **Remove** (keep the files or delete them).
- **Add:** the round violet **+** button at the bottom right opens a sheet with a box for magnet links or `.torrent`
  URLs, a **Paste** button and **Choose .torrent files**.
- **Download:** a single file is sent straight from disk and can resume. A folder is first zipped on the server
  (**Prepare zip**, no compression, with progress in the sheet), then saved like a file, with a size and resume.
  Prepared zips live in `zips/` next to `server.py` (or `TORRDO_ZIPS`), take as much disk as the folder, and are
  deleted after a day without downloads or when the torrent is removed; admins can clear them all at once.
- **Manage:** pause or resume a torrent, or remove it, either keeping its files on the seedbox or deleting them.
  Works with qBittorrent 4.x and 5.x.
- **Look:** cream background and a serif title in light mode, true black in dark mode, following the iPhone's setting.
- qBittorrent's credentials stay on the server and never reach the phone.

## Requirements

- The same machine as qBittorrent, as a user that can read qBittorrent's download folder. torr.do sends files from
  the paths qBittorrent reports, so it can't run on a different machine.
- Python 3.8 or later.
- qBittorrent 4.x or 5.x with its **Web UI** turned on (Tools → Options → Web UI), and its username and password.
- HTTPS in front of torr.do: logins use a `Secure` cookie, which Safari only keeps over HTTPS.

## Self-host on your own server

For a Linux machine that runs qBittorrent (on a seedbox like Ultra.cc, see the next section instead).

1. Copy this folder to the server, e.g. `/opt/torrdo`, owned by the user that will run it.
2. Create `/opt/torrdo/.env`, then `chmod 600 /opt/torrdo/.env`:

   ```
   QBIT_URL=http://127.0.0.1:8080
   QBIT_USER=<qbittorrent username>
   QBIT_PASS=<qbittorrent password>
   HOST=127.0.0.1
   PORT=8787
   ```

   Use qBittorrent's Web UI port in `QBIT_URL`. Keep `HOST=127.0.0.1` behind a reverse proxy.
3. Put HTTPS in front of it. Pick one:
   - **A reverse proxy.** With Caddy, which gets the certificate for you:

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

     For nginx, use the `location` block from **A. Ultra's own subdomain** below in your own `server` block. torr.do
     works under a sub-path (`/torrdo/`) or at the root of a domain.
   - **torr.do's own HTTPS.** Add `HOST=0.0.0.0`, `TLS_CERT=/path/to/fullchain.pem` and `TLS_KEY=/path/to/privkey.pem`
     to `.env` (e.g. from Let's Encrypt), and restart torrdo when the certificate renews.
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

5. Get the one-time **setup code** from the log, open torr.do's address and create the admin account:

   ```bash
   sudo journalctl -u torrdo | grep "setup code"
   ```

   Add everyone else from **Users** in the app, or with `python3 /opt/torrdo/server.py adduser <name>` run as the
   service's user.

## Set up on Ultra.cc

Over SSH on the seedbox:

1. Copy this folder to `~/torrdo`.
2. Find qBittorrent's Web UI port: `grep -i 'WebUI\\Port' ~/.config/qBittorrent/qBittorrent.conf`.
3. Pick a free port for torr.do from `app-ports free`, and check nothing already listens on it (`ss -ltn | grep :<port>`):
   the list leaves out ports your own custom apps use.
4. Create `~/torrdo/.env`, then `chmod 600 ~/torrdo/.env`:

   ```
   QBIT_URL=http://127.0.0.1:<qbittorrent port>
   QBIT_USER=<qbittorrent username>
   QBIT_PASS=<qbittorrent password>
   PORT=<free port>
   ```

5. Nothing to do for logins yet: on its first start (step 7) torr.do prints a **setup code** to its log. Open the app,
   enter the code and choose the admin's username and password; then add everyone else from **Users** in the app.

   The same can be done over SSH, with changes applying immediately: `adduser <name>` (asks for the password, 8+
   characters), `passwd <name>`, `deluser <name>`, `admin <name>` / `unadmin <name>` to change a role, and `users`
   to list them, e.g. `python3 ~/torrdo/server.py admin <name>`.
6. Pick how to serve it over HTTPS: **A** or **B** below.
7. Run it as a user service. Create `~/.config/systemd/user/torrdo.service`:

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

   Then start it:

   ```bash
   systemctl --user daemon-reload && systemctl --user enable --now torrdo
   ```

   See its logs, including the first-run setup code, with `journalctl --user -u torrdo -f`.

### A. Ultra's own subdomain

Address: `https://<user>.<server>.usbx.me/torrdo/`. Ultra's nginx handles HTTPS and torr.do only listens on localhost.

Create `~/.apps/nginx/proxy.d/torrdo.conf`. Check Ultra's "custom nginx proxy" docs for the exact path on your plan.

```nginx
location /torrdo/ {
    proxy_pass http://127.0.0.1:<PORT>/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_buffering off;            # stream big downloads straight through
    proxy_max_temp_file_size 0;
    proxy_read_timeout 1h;
    client_max_body_size 10m;       # .torrent uploads
}
```

Then run `app-nginx restart`.

### B. Your own subdomain and port, reusing the Plex certificate

Address: `https://<your subdomain>:<PORT>/`. This is the same setup as your Plex address. torr.do serves HTTPS itself,
so add this to `.env`:

```
HOST=0.0.0.0
TLS_CERT=/home/<user>/torrdo/cert.pem
TLS_KEY=/home/<user>/torrdo/key.pem
```

Plex uses a `.p12` file. Convert it to PEM once (add `-legacy` if OpenSSL 3 complains):

```bash
openssl pkcs12 -in /path/to/plex.p12 -clcerts -nokeys -out ~/torrdo/cert.pem
```

```bash
openssl pkcs12 -in /path/to/plex.p12 -nocerts -nodes -out ~/torrdo/key.pem && chmod 600 ~/torrdo/key.pem
```

When the certificate renews, convert it again and run `systemctl --user restart torrdo`.

## Install on iPhone

Open the address in Safari, then tap Share → **Add to Home Screen**. The home-screen app keeps its own cookies, so you
log in once inside it.

## Notifications

torr.do can send push notifications when a torrent finishes (`Downloaded: <name>`) or a prepared zip finishes
(`Zip ready: <name>`). They go only to the torrent's owner on each device they subscribed; admins also get only their
own.

Turn them on per device from the account menu → **Notifications**. On iPhone and iPad, this needs iOS/iPadOS 16.4 or
later and the app opened from the Home Screen (Share → **Add to Home Screen**); notifications don't work in a Safari tab
there.

On the server, notifications need HTTPS (already required for the home-screen app) and the optional `cryptography`
package:

```bash
python3 -m pip install --user cryptography
```

Or install your distro's `python3-cryptography` package, then restart torr.do. Without `cryptography`, everything else
works and the **Notifications** switch is hidden.

The server creates `vapid.pem` (signing key) and `push.json` (subscriptions) next to `users.json`. Keep `vapid.pem` with
your backups: if it changes, every device must turn notifications off and on again.

## Search

The magnifier in the header searches with qBittorrent's own search plugins, with category chips (Movies, TV, Music,
and so on). Tap **Add** on a result to add it as your torrent. Everyone can search, but only the sources an admin
turned on are used.

**Setup (admin):** open Search, or the account menu → **Search sources**, and choose which plugins torr.do offers, then
tap **Save**. All plugins start on except ones whose names look adult; plugins installed later start off and are
marked "New". These choices live in `search.json` next to `users.json`; qBittorrent's own plugin settings stay as they
are.

Plugins are installed and updated in qBittorrent's Web UI (Search tab → Search plugins), and qBittorrent needs Python 3
on its machine to run them. Plugins that need settings, such as the Prowlarr plugin's address and API key, are set up
in their own config files next to the plugin. torr.do keeps result links on the server, so keys inside them are
never sent to the browser.

## Logs

torr.do writes `<ISO time> <LEVEL> <message>` to stderr, which systemd sends to the journal (`journalctl --user -u torrdo -f`,
or `sudo journalctl -u torrdo -f` for a system service). Set `LOG_LEVEL=debug` in `.env` (`info` by default) to also log
static files, the 3 s torrent poll, and every qBittorrent API call. Passwords, cookies, and download tokens are never logged.

## Test

```bash
python3 test_server.py
```

This runs the server against a fake qBittorrent and checks login, the torrent list, single-file and Range downloads,
the folder zip, and adding torrents.
