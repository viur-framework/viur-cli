---
covers: [viur_cli.build.build, viur_cli.build._build, viur_cli.build._clean]
status: accepted
---
## Seam

A build step is an entry in the `builds` section of the profile in
`project.json` (`default.builds.<name>`, unless the profile defines its own
`builds`) with a `kind`. A new kind is one `case` in `viur_cli.build._build` and one
in `viur_cli.build._clean`. The recognised keys per kind are documented on
those two functions; the config shape is not validated anywhere else.

## Rules

- Every kind gets a `_clean` case, even if it is `pass`. An unknown kind
  aborts the whole `viur build clean` run, not just that entry.
- Generated folders are removed only through `utils.rmdir`. Never call
  `shutil.rmtree` on a path that comes from `project.json`.
- Builds run in JSON declaration order. That order is the only sequencing
  mechanism; there is no dependency graph and none is planned.
- `command` runs through `utils.system` with `shell=True`. `project.json`
  is trusted input; do not put user-supplied strings into a build command.

## Traps

- `target` is relative to `distribution_folder`, `source` is relative to
  `sources_folder`. Two different roots in the same entry.
- `utils.rmdir` refuses the working directory itself and anything outside
  it, after resolving symlinks. `_clean` additionally requires `target` to
  be a plain folder name (`utils.is_plain_folder_name`) and aborts if
  `distribution_folder` is the project directory or if the target is, or
  contains, `sources_folder`. `package._run_op` applies the same plain-name
  rule to its own `target`.
- The `admin`, `vi` and `scriptor` entries are ordinary `exec` builds whose
  `command` is `viur <x> install [version] [profile]`, written by
  `ProjectConfig.migrate` and `package._store_version`. `viur build release`
  therefore downloads
  the frontends from GitHub every time. The `version` key on these entries
  is informational (`viur env`); pinning happens only through the version
  inside the command string.
- `ProjectConfig.migrate` rewrites stored `viur package install <comp>`
  commands to `viur <comp> install` on load. Not rewritten: `viur package
  install all` inside a longer command or with a version other than
  `latest`, and any `viur package update ...`. Those still need the
  `package` shim, which is scheduled for removal in v4.0.
- `additional_args` is accepted by `viur build release` and `viur build
  app` and ignored by every kind.

## Why not

- **Why no `npm run clean`**: not every frontend defines it. The explicit
  `clean` key on the entry is the hook for that; it runs for every kind
  after the kind-specific cleanup.

## See also

- `docs/adr/package.md` for the frontend install entries.
- `docs/adr/utils.md` for the `rmdir` guard.
