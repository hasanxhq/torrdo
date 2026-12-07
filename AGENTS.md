# Working on torr.do

torr.do is a small self-hosted web app (PWA) for iOS. You add torrents to qBittorrent from it and download finished
ones to the phone. See [README.md](README.md) for what it does and how to deploy it.

## Layout

- `server.py`: the whole server. Python standard library only, so keep it free of dependencies. It must run on
  Python 3.8+, the oldest version the seedbox may have.
- `static/`: the app page, web manifest and icon, served as-is with no build step.
- `test_server.py`: self-test against a fake qBittorrent.

## Tests

```bash
python3 test_server.py
```

The suite takes about 10 seconds, so run all of it before every commit. CI (`.github/workflows/ci.yml`) runs it on
Python 3.8 and the latest 3.x.

## Version

The version is `__version__` in `server.py`, the only place it lives. Record changes under "Unreleased" in
`CHANGELOG.md`.

## Git workflow

Every collaborator (human or agent) follows these rules.

- **Branches:** `main` holds released versions only. `dev` is the default branch and holds integrated, tested work.
  Each piece of work gets its own branch cut from the latest `dev`, named for the work (e.g. `fix-zip-names`).
- **Never commit or push to `main` or `dev` directly.** Check `git branch --show-current` before committing.
- **Pull requests:** open the PR into `dev` as a draft at the first commit (`gh pr create --draft`). Before marking
  it ready (`gh pr ready`), merge the latest `dev` into the branch, rerun the tests and update the description.
- **Before pushing,** check the branch's PR is still open (`gh pr view`). Never push to a merged branch: start a new
  one from `dev`.
- **Keep branches current by merging `dev` in, not rebasing.** Never force-push, and never amend or rebase pushed
  commits. Undo with `git revert`.
- **Commits:** each commit is one logical change with the tests passing, and its message says what changed, why, and
  the test result. Push right after committing.
- **Other people's work:** only push to branches you created. Never discard, stash or commit changes you didn't make.
  Use your own worktree (`git worktree add ../torrdo-<topic> -b <topic> dev`) rather than switching branches in a
  shared checkout.
- **Merging into `dev`:** only ready (non-draft) PRs with green CI. Squash or merge commit. Delete the branch after.
- **Releases** (only when the owner asks): cut `release/vX.Y` from `dev`; on it, only fixes, the version bump, the
  changelog entry and docs. PR into `main` (CI enforces that only `release/*` and `hotfix/*` may target `main`),
  merge with a merge commit (never squash) once CI passes and the owner approves, tag `vX.Y.0` on `main`, create a
  GitHub release from the changelog entry, then merge `main` back into `dev` through a PR.
- **Hotfixes:** `hotfix/<name>` from `main`, with the fix, a test, a patch version bump and a changelog entry. Same
  path into `main`, tag `vX.Y.Z`, then merge `main` back into `dev`.
- **Tags:** `vX.Y.Z` only on `main`. Never move or delete a pushed tag.
