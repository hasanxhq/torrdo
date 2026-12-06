# torrdo

A small web app (PWA) you save to your iPhone's home screen. With it you can add torrents to qBittorrent on your seedbox
and download finished ones to the phone: single files as they are, folders as a `.zip`.

It's one Python file using only the standard library (Python 3.8+), with nothing to install. It runs on the seedbox
next to qBittorrent and talks to it over localhost.

## How it works

- **Roles:** an **admin** sees and manages every torrent and, under **Users**, adds people, resets their passwords
  and removes them. A **regular user** only sees the torrents they added; the server refuses the rest.
- **Users:** each person has their own username and password, stored as salted PBKDF2 hashes in `users.json` next to
  `server.py`. A login lasts 30 days, in an HttpOnly cookie. Wrong guesses are slowed to one per second. Changing a
  user's password or deleting them ends their sessions. **Log out** expires the cookie on that device only.
- **Mine:** every torrent a user adds is tagged `torrdo-<username>` in qBittorrent, by the server (so nobody can add
  under someone else's name). **Mine** is the default tab; admins also get All, Active and Done.
- **Add:** magnet links, `.torrent` URLs, or `.torrent` files picked from the Files app.
- **Download:** a single file is sent straight from disk and can resume. A folder is zipped on the fly without
  compression, so there's no wait and no temp file, but iOS shows no progress bar for it and can't resume it.
  **Files** lists a finished folder's contents so each file can be saved on its own, with resume.
- **Manage:** pause or resume a torrent, or remove it, either keeping its files on the seedbox or deleting them.
  Works with qBittorrent 4.x and 5.x.
- **Look:** cream and beige in light mode, true black in dark mode, following the iPhone's setting.
- qBittorrent's credentials stay on the seedbox and never reach the phone.

## Set up on Ultra.cc

Over SSH on the seedbox:

1. Copy this folder to `~/torrdo`.
2. Find qBittorrent's Web UI port: `grep -i 'WebUI\\Port' ~/.config/qBittorrent/qBittorrent.conf`.
3. Pick a free port for torrdo from `app-ports free`, and check nothing already listens on it (`ss -ltn | grep :<port>`):
   the list leaves out ports your own custom apps use.
4. Create `~/torrdo/.env`, then `chmod 600 ~/torrdo/.env`:

   ```
   QBIT_URL=http://127.0.0.1:<qbittorrent port>
   QBIT_USER=<qbittorrent username>
   QBIT_PASS=<qbittorrent password>
   PORT=<free port>
   ```

5. Nothing to do for logins yet: on its first start (step 7) torrdo prints a **setup code** to its log. Open the app,
   enter the code and choose the admin's username and password; then add everyone else from **Users** in the app.

   The same can be done over SSH, with changes applying immediately: `adduser <name>` (asks for the password, 8+
   characters), `passwd <name>`, `deluser <name>`, `admin <name>` / `unadmin <name>` to change a role, and `users`
   to list them, e.g. `python3 ~/torrdo/server.py admin <name>`.
6. Pick how to serve it over HTTPS: **A** or **B** below.
7. Run it as a user service. Create `~/.config/systemd/user/torrdo.service`:

   ```ini
   [Unit]
   Description=torrdo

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

Address: `https://<user>.<server>.usbx.me/torrdo/`. Ultra's nginx handles HTTPS and torrdo only listens on localhost.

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

Address: `https://<your subdomain>:<PORT>/`. This is the same setup as your Plex address. torrdo serves HTTPS itself,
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

## Test

```bash
python3 test_server.py
```

This runs the server against a fake qBittorrent and checks login, the torrent list, single-file and Range downloads,
the folder zip, and adding torrents.
