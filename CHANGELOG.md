# Changelog

## Unreleased

### Added
- iOS home-screen web app: log in, add magnet links, `.torrent` URLs or `.torrent` files, and watch progress.
- Downloads of finished torrents: single files directly (resumable), folders as a streamed uncompressed zip.
- Single-password login with a 30-day signed cookie, throttled to one guess per second.
- Ultra.cc deployment guide in the README.
- Pause, resume and remove torrents (optionally deleting their files), and log out.
- Per-file downloads for finished folder torrents.
- Redesigned app: cream and beige light theme, true-black dark theme, blue accents, All / Active / Done tabs.
- User accounts: individual usernames and passwords (`server.py adduser|passwd|deluser|users`), replacing the
  single `TORRDO_PASSWORD`. Torrents are tagged with the user who added them, shown in a new **Mine** tab.
- Admin and regular users. Regular users only see and manage their own torrents (enforced by the server); admins see
  everything and manage people under **Users**. **Mine** is the default tab.
- First-run setup page that creates the admin account, guarded by a one-time code printed to the server log.
  `server.py admin|unadmin <name>` changes a role from the command line.

### Fixed
- On iOS, **Save** from the home-screen app opened the file in a full-screen viewer with no way back. Saves now
  open in Safari's sheet, which offers to download, using short-lived signed links (the sheet doesn't share the
  app's login), and files are always sent as plain downloads.
