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
