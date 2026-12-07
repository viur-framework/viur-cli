---
covers: [viur_cli.package.package, viur_cli.package._run_op, viur_cli.package.get_version_info, viur_cli.package.REPOS]
status: accepted
---
## Seam

A downloadable frontend component needs three things, all in
`package.py`: an entry in `REPOS` (GitHub repo and release asset name), a
handler in the `handlers` dict inside `viur_cli.package._run_op`, and a
click group `viur <component>` with `install` and `update` that call
`_run_op`. Missing one of the three means the `all` path skips the
component silently.

## Rules

- Every install goes through `_run_op`. It owns the `builds.<comp>.target`
  guard (plain folder name only, because the target ends in
  `shutil.rmtree`). Never call an `_install_*` function directly.
- `get_version_info` is not a lookup. On a validated release it creates or
  updates `builds.<comp>` via `_store_version` (in the profile if it defines
  `builds`, else in `default`) and saves if the version changed. If the
  release cannot be verified it returns `(None, url)` and leaves
  `project.json` alone. Do not call it to "just check" a version.
- `viur package ...` is a compatibility shim for v4.0 removal. New
  behaviour goes into the `viur <component>` groups, not into `package`.

## Traps

- `all` means different sets per operation: on `install` it is `admin` +
  `scriptor` (never `vi`), on `update` it is whatever is in the profile's
  `builds`.
- `REPOS["admin"]` and `REPOS["vi"]` both name the asset `viur-vi.zip`.
  That is not a copy-paste error: the `vi-admin` releases publish their
  asset under that name (checked against the GitHub API, 2026-09-18).
- All three installers unpack into a temporary staging folder, so a broken
  archive leaves the existing installation alone. `_install_admin` and
  `_install_vi` then replace `distribution_folder/<target>` with the staged
  tree. `_install_scriptor` removes `distribution_folder/<target>` and lays
  the `deploy/` tree of the archive over `distribution_folder`. The zips
  have different layouts; check the archive before unifying the three
  functions.
- Version resolution uses `requests` against the unauthenticated GitHub
  API (60 requests per hour). If the API cannot be reached or the quota is
  used up, a warning is printed, the download URL is built from the
  unvalidated version string and the install proceeds. Any other API
  error, an unreadable answer or a release without the expected asset
  aborts.
- The command string is written into `project.json` only when the `builds`
  entry is created, and it carries the version only if that first install
  named one. `install <comp>` without a version writes
  `viur <comp> install`, which resolves to `latest` on every future
  `viur build release`. Later installs update only the `version` key.

## Why not

- **Why a shared `_run_op` behind both the deprecated and the new
  command surface**: the deprecation is a rename, not a behaviour change.
  Two code paths would drift before v4.0.

## See also

- `docs/adr/build.md` for what the written `builds` entries do at build
  time.
- `docs/adr/utils.md` for `rmdir`.
