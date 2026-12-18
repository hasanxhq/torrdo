# Changelog

## Unreleased

### Changed
- README rewritten for anyone self-hosting torr.do: a features overview, generic install steps (with a
  section for seedboxes without root), and a table of every setting.
- README shows screenshots of the torrent list, folder details and search.

## 0.2.1 (2026-12-07)

### Changed
- New app icon: a lilac download arrow landing on a dot (the "." in torr.do) on black, replacing the plain
  blue arrow. Re-add torr.do to the Home Screen to pick it up.

## 0.2.0 (2026-12-07)

### Added
- Folder downloads are prepared as a zip on the server first (**Prepare zip**, with progress), then saved with a
  size and resume. Prepared zips are kept for a day after their last download and removed with their torrent.
- Admins can see how much disk prepared zips use and clear them.
- Web push notifications (`Downloaded: <name>` and `Zip ready: <name>`) sent to the torrent's owner per subscribed
  device via the account menu → **Notifications**. Requires HTTPS, the optional `cryptography` package on the server
  (without it the switch is hidden), and on iPhone/iPad iOS/iPadOS 16.4+ opened from the Home Screen.
- Search, through qBittorrent's search plugins, with category chips. Admins choose which plugins torr.do offers
  (adult-looking ones start off, newly installed ones start off and marked new); result links stay on the server.
- After a server update, open apps show "torr.do has been updated" with a **Reload** button, so there's no need to
  close and reopen the home-screen app.
- Logs for debugging: one line per request (user, status, bytes, time, ranges; download tokens redacted),
  plus sign-ins, zip builds and qBittorrent errors. `LOG_LEVEL=debug` adds the 3-second polls and static files.
  Timestamps carry the UTC offset.

### Changed
- The home screen is redesigned: one list with **All**, **Downloading** and **Ready** filters and counts, a speed
  card with a short graph, a row per torrent with a colored initial, a sheet with files, zips, pause/resume and
  removal, and a **+** button for adding. Admins switch between their own torrents and everyone's in the header.
- The app is now called **torr.do**: page title, home-screen name, headings, log lines and docs. Cookies, the
  `torrdo-<user>` tags, the `X-Torrdo` header, `TORRDO_USERS`, file paths and service names stay as they are, so
  nobody is logged out and existing torrents keep their owners.

### Fixed
- A POST with a negative or invalid `Content-Length` is refused at once. Before, the server read the body with no
  size limit, so anyone who could reach its port (other accounts on a shared seedbox, for example) could exhaust its
  memory.
- Idle or stalled connections are closed after 2 minutes instead of holding a server thread forever.
- Prepared zips are now swept every hour, so they really are deleted a day after their last download. Before, the
  sweep ran only at startup and when a new zip was built.
- Folder zips skip symlinks. qBittorrent turns symlinks that point outside a torrent into self-loops, which made the
  zip fail.
- Server errors no longer say "qBittorrent error" when the problem is local, and an error during a download no longer
  writes a JSON message into the file. Failed TLS handshakes are logged at debug level only.

## 0.1.1 (2026-12-07)

### Fixed
- Interrupted single-file downloads (for example when Safari is sent to the background) start over instead of
  resuming. Files are now sent with `ETag` and `Last-Modified`, `If-Range` is honoured, and download links stay valid
  for about a day instead of 1-2 hours. Folder zips are built on the fly and still can't resume; save a folder's
  files one by one from **Files** for resumable downloads.

## 0.1.0 (2026-12-07)

First release: a self-hosted iOS home-screen web app that drives qBittorrent on a seedbox and serves finished
downloads to the phone. Runs on the same machine as qBittorrent; Python 3.8+ standard library only. Setup guides
for your own server and for Ultra.cc in the README.

### Added
- Add torrents from magnet links, `.torrent` URLs or `.torrent` files, and watch their progress.
- Save finished torrents to the device: single files directly (resumable), folders as a streamed uncompressed zip,
  or each file of a folder on its own.
- Pause, resume and remove torrents, optionally deleting their files.
- User accounts with individual passwords (PBKDF2 hashes, 30-day signed cookies, one wrong guess per second).
- Admin and regular users. Regular users only see and manage torrents they added (enforced by the server); admins
  see everything and add, reset and remove people under **Users**.
- First-run setup page that creates the admin account, guarded by a one-time code printed to the server log.
- Command line user management: `server.py adduser|passwd|deluser|admin|unadmin <name>` and `users`.
- **Mine** tab (the default) for each user's torrents; admins also get All, Active and Done.
- Cream and beige light theme, true-black dark theme, blue accents.
- On iOS, **Save** from the home-screen app opens the download in the Safari app (via `x-safari-https://` and
  short-lived signed links), since the home-screen app can't save large files itself.
