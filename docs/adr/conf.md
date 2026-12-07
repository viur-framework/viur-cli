---
covers: [viur_cli.conf.Config, viur_cli.conf.ProjectConfig, viur_cli.conf.ScriptorConfig, viur_cli.conf.print_changelog_from_github]
status: accepted
---
## Seam

A new on-disk config file is a subclass of `viur_cli.conf.Config` with
`FILENAME` and `VERSION` set and `migrate()` overridden. Nothing else.

Commands never build their own instance. They use the module globals
`viur_cli.conf.config` (project.json) and `viur_cli.conf.scriptor_config`
and call `config.get_profile(profile)` inside the command body.

Schema changes to `project.json` go into `ProjectConfig.migrate()` as a
new `if self["format"] == "<old>"` block plus a bump of `VERSION` and of
the allowed-format list in the format check of `migrate()`.

## Rules

- No second `ProjectConfig()` anywhere. `load()` runs `os.chdir` and
  `migrate()` again, and `migrate()` may prompt interactively, call the
  GitHub releases API and rewrite `project.json`.
- `config` is `None` when no `project.json` is found (`ConfigNotFound`);
  the import stays silent and the cwd is restored, so `viur --help`, shell
  completion and the mkdocs shim work outside a project. A `project.json`
  that exists but cannot be loaded gives an `_UnusableConfig`, which prints
  the loader error and exits with 1 on first use. Never touch `config` at
  module import time in a command module.
- `migrate()` must be idempotent. It runs on every CLI invocation, not only
  after an upgrade, and saves only when the result differs from the file on
  disk.
- Renaming a `project.json` key needs a migrate step or a read fallback.
  `appyaml_substitution` is the current key; the misspelled
  `appyaml_substitition` is still read by `cloud.deploy` with a deprecation
  warning and is not rewritten by `migrate()`.
- Profile names `format` and `default` are reserved. `default` is the base
  layer every profile is merged onto.

## Traps

- `load()` changes the process cwd to the project root and every command
  relies on it: relative paths in `project.json` are relative to the
  project root, not to where the user typed `viur`. Do not "fix" a path
  bug by resolving against the user's cwd.
- `get_profile()` is a shallow merge (`default.copy() | self[profile]`).
  A profile that defines its own `builds` replaces the whole `builds` dict
  of `default`; nested keys are not merged.
- Passing `path=` to the constructor turns "file not found at filesystem
  root" into "create the file at `path`". `ScriptorConfig(path=config.path)`
  uses this; `ProjectConfig()` never does and raises `ConfigNotFound` instead.
- `ScriptorConfig` is discovered by the same walk-up as `project.json`. A
  `viur_scriptor_config.json` in a parent directory shadows the project's.
- `cli-version` in `project.json` is compared to the running CLI version on
  every run. A mismatch triggers a network call for release notes and a
  save. Offline this only prints an error and continues.
- `self["format"]` is set before `load()` and overwritten by the file
  content; the format check in `migrate()` (`echo_fatal` on an unknown
  value) is the only validation.

## Why not

- **Why a `dict` subclass and not a dataclass**: deferred on purpose (see
  the comment at the bottom of `conf.py`). A dataclass next to the dict
  globals would double the migration surface. Replace it in one step or
  not at all.
- **Why catch `ConfigNotFound` and `SystemExit` at import**: the
  alternative (lazy loading) touches every command. Until that lands
  `_load_config` stays; removing it breaks `viur --help` outside a project
  and with a broken `project.json`.
- **Why `migrate()` compares against the file before saving**: a format
  upgrade must persist before the command runs, but an unchanged file must
  not be rewritten on every invocation.

## See also

- `docs/adr/cli.md` for how command modules get hold of `config`.
- `docs/adr/build.md` for the `builds` section that `migrate()` rewrites.
