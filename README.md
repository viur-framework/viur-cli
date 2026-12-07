<div align="center">
    <img src="https://github.com/viur-framework/viur-artwork/raw/main/icons/icon-cli.svg" height="196" alt="A hexagonal logo of the viur-cli" title="viur-cli">
    <h1>viur-cli</h1>
    <a href="https://pypi.org/project/viur-cli/">
        <img alt="Badge showing current PyPI version" title="PyPI" src="https://img.shields.io/pypi/v/viur-cli">
    </a>
    <a href="LICENSE">
        <img src="https://img.shields.io/github/license/viur-framework/viur-cli" alt="Badge displaying the license" title="License badge">
    </a>
    <br>
    Command-line interface for <a href="https://www.viur.dev">ViUR framework</a> project maintenance.
</div>

## What it is

A ViUR project has a handful of recurring chores: start it locally, build its
frontends, install the admin bundle, regenerate the requirements for App Engine,
deploy to Google Cloud, audit the dependencies. Each of them is a different tool
with its own arguments, and each needs the same three facts about the project:
which App Engine project it belongs to, where the deploy folder is, what the
version string is.

`viur-cli` puts these facts into one file, `project.json`, and puts the chores
behind one command, `viur`. The file holds a `default` profile and any number of
named profiles on top of it, so `viur cloud deploy app live` and
`viur cloud deploy app develop` differ in one argument and not in a checklist.

What comes with it:

- **Profiles.** Every profile inherits `default` and overrides what differs,
  typically `application_name` and `version`. The overlay is shallow: a profile
  that defines `builds` or `gcloud` replaces the whole object of `default`.
- **Builds in declaration order.** The `builds` section lists npm/pnpm bundles and
  shell steps; `viur build release` runs them top to bottom.
- **Frontend bundles as packages.** `viur admin install`, `viur vi install` and
  `viur scriptor install` fetch a released bundle from GitHub and unpack it into
  the deploy folder. Without a version they install the latest release; to pin
  one, name it in the command (`viur admin install 5.0.3`).
- **Version strings with placeholders.** `live-$(year)-$(month)-$(day)` or
  `dev-$(user)-$(ref)` are resolved at deploy time.
- **A security gate.** `viur check` runs `pip-audit` over
  `<distribution_folder>/requirements.txt` of the given profile as it is on
  disk, and `npm audit` / `pnpm audit` over every npm/pnpm build of that
  profile. The requirements file has to be pinned and fully hashed, which is
  what `viur update requirements` writes. What cannot be audited does not
  pass: a missing or rejected requirements file, a missing `uvx`, `npm` or
  `pnpm`, or an audit that cannot complete counts like a finding. Two limits:
  `viur check` reports on the terminal and always exits with 0, so it does not
  fail a pipeline on its own, and outside a ViUR project it audits nothing and
  passes.
  `viur cloud deploy app` first offers to regenerate the requirements file (it
  asks with default no; `--yes` regenerates without asking), then runs the check
  for the profile it deploys on the file as it is then, then uploads. When the
  check does not pass, the deploy asks for confirmation before it continues,
  also with `--yes`.

## Requirements

| What | What for |
|---|---|
| Python 3.11 or newer | the CLI itself |
| [`uv`](https://docs.astral.sh/uv/) 0.9.15 or newer | installs the CLI and regenerates `deploy/requirements.txt`; its `uvx` runs `pip-audit` in `viur check` |
| [`gcloud`](https://cloud.google.com/sdk) | `viur run` (login check) and everything under `viur cloud`; the backup and bucket copy commands also call its `gsutil` |
| `git` | `viur create` and the `$(ref)` placeholder |
| `python3` | `viur create` runs the setup wizard of `viur-base` with it |
| `npm` | builds of `kind: npm` and their audit in `viur check` |
| `pnpm` | builds of `kind: pnpm` and their audit in `viur check`; the audit needs pnpm 11.28.13 / 12.22.0 or newer, older versions can report advisories as clean and fail the check |
| [`app_server`](https://github.com/viur-framework/viur-app_server) | the local development server behind `viur run`; installed as a dependency of `viur-cli` |

macOS and Linux. The CLI warns at start when `uv` is older than the version it
was tested with.

## Installation

Inside a ViUR project, as a development dependency:

```
uv add --dev viur-cli
uv run viur --version
```

Or once for the user, independent of any project:

```
uv tool install viur-cli
```

Updating is `uv lock --upgrade-package viur-cli` in the project, or
`uv tool upgrade viur-cli` for the global install.

Coming from v2: the `project.json` format is unchanged, but v3 is `uv` only and
a project still on `Pipfile` has to migrate first. The steps and the renamed
commands are in the [migration guide](https://viur-framework.github.io/viur-cli/migration/v2-to-v3/).

## Getting started

```
viur create my-project        clone viur-base and run its setup wizard
cd my-project
viur admin install            fetch the admin frontend into deploy/admin
viur run                      start the app locally via app_server
viur build release            run the build steps of project.json
viur cloud deploy app         audit and deploy the default profile
```

`viur-base` brings the `project.json` along and the wizard fills in the
project name. From then on every `viur` command finds the file by walking up
from the current directory, so the commands work from any subfolder of the
project.

`viur run` needs application default credentials
(`gcloud auth application-default login`), because the local app_server talks to
Google Cloud with that account. It tells you which account it found.

## Commands

The reference is generated from the code and lives at
<https://viur-framework.github.io/viur-cli/commands/>. `viur -h` and
`viur <command> -h` show the same texts. In short:

| Command | Effect |
|---|---|
| `viur create <name> [args]...` | clone `viur-base` into `./<name>` and run its setup wizard `clean-base.py`; further arguments are passed on to the wizard |
| `viur run [profile] [args]...` | start the app locally via `app_server`; further arguments are passed on to it |
| `viur check [profile]` | audit Python dependencies and the npm/pnpm builds of the profile for known vulnerabilities |
| `viur build release [profile]` | run every entry of the profile's `builds` section in declaration order |
| `viur build app <name> [profile]` | run a single build entry |
| `viur build clean [name] [profile]` | drop build artifacts of one or all entries |
| `viur admin`, `viur vi`, `viur scriptor` | `install [version] [profile]` or `update [profile]` the respective frontend bundle |
| `viur cloud deploy <app\|index\|cron\|queue\|cloudfunction> [profile]` | deploy to Google Cloud; `--ext` appends `-<ext>` to the version, `--yes` skips the requirements question and passes `-q` to gcloud, `--skip_checks` skips the audit, `--database` deploys `index` to a named Datastore database, `--name` selects the function for `cloudfunction` |
| `viur cloud init` | bootstrap a fresh App Engine project by deploying its cron and queue configs |
| `viur cloud create function` | add a cloud function entry to `project.json` |
| `viur cloud enable\|disable backup` | create or remove the backup bucket `backup-dot-<application_name>` and its IAM bindings, always for the `default` profile |
| `viur cloud get\|setup gcroles [profile]` | meant to export IAM role bindings to `<profile>_roles.json` and apply them back; not functional at the moment |
| `viur cloud copy <bucket2bucket\|bucket2local\|local2bucket>` | copy data between buckets, or between a bucket and the Datastore |
| `viur cloud cleanup` | run `gcloud datastore indexes cleanup` against `deploy/index.yaml` |
| `viur update requirements [profile]` | export the locked dependencies of the project, without the dev group, into `<distribution_folder>/requirements.txt` with hashes via `uv export` |
| `viur env [profile]` | print the `format`, the recorded version of every build entry, the versions of the tools involved and the gcloud account |
| `viur project list [profile]` | print the resolved profile |
| `viur script ...` | pull, push and run Scriptor scripts, see below |
| `viur setup-autocomplete [--shell]` | install tab completion for bash, zsh or fish; `autocomplete-info` and `uninstall-autocomplete` go with it |

Most commands take the profile as an optional positional argument that defaults
to `default`. Where other optional positionals come first, they have to be
spelled out to reach it: `viur admin install latest live`,
`viur cloud init gcloud live`, `viur cloud cleanup gcloud datastore live`.
`viur cloud enable|disable backup` and `viur script ...` take no profile.

`viur cloud deploy app` always deploys with `--no-promote`: the new version gets
no traffic until it is promoted. When gcloud fails, `viur cloud deploy` exits
with gcloud's exit code. Other aborts still end with exit code 0: a declined
confirmation after a failed check, a missing or invalid `index.yaml`, and
`--database` on anything but `index`. Arguments meant for gcloud go after `--`.

`viur cloud deploy app` aborts when a value in an `appyaml_substitution` object
is not a string (quote numbers in `project.json`), and when `appyaml` names
another file while the deploy folder still contains an `app.yaml`. An `app.yaml`
that an interrupted deploy left hidden as `.app.yaml` is restored by the next
`viur cloud deploy app`; if both files exist, a deploy with substitution aborts
and asks you to remove the leftover. A profile that still uses the deprecated key
`appyaml_substitition` gets a warning on every `viur cloud deploy app`.

`viur package <install|update> <admin|vi|scriptor|all>` still works but prints a
deprecation warning and is removed in v4.0. `viur admin install` and its
siblings replace it; `all` has no successor, run the commands per component.

## The project.json

```json
{
    "format": "2.0.0",
    "default": {
        "application_name": "my-app",
        "version": "live-$(year)-$(month)-$(day)",
        "distribution_folder": "./deploy",
        "sources_folder": "./sources",
        "builds": {
            "admin": {
                "kind": "exec",
                "command": "viur admin install",
                "version": "5.0.3"
            },
            "frontend": {
                "kind": "npm",
                "source": "frontend",
                "command": "build"
            }
        },
        "gcloud": {
            "region": "europe-west3",
            "max-instances": "1"
        }
    },
    "develop": {
        "application_name": "my-app-dev",
        "version": "dev-$(user)"
    }
}
```

`format` is the schema version and is maintained by the CLI, which rewrites
older files on load; it also keeps a top-level `cli-version` key. Everything
else lives in profiles: `default` and any number of named profiles, each of
which is `default` overlaid with its own top-level keys.

| Key | Effect |
|---|---|
| `application_name` | the App Engine project id; `viur run` and `viur cloud` act on it |
| `version` | the App Engine version to deploy; placeholders are resolved first, then the result is lowercased and stripped to `a-z`, `0-9` and `-` |
| `distribution_folder` | the folder uploaded to App Engine, default `./deploy` in `viur-base` |
| `sources_folder` | where npm/pnpm builds find their `source` |
| `builds` | build steps, see below |
| `gcloud.region`, `gcloud.max-instances` | passed to `gcloud run deploy` by `viur cloud deploy cloudfunction` |
| `gcloud.functions.<name>` | cloud function definitions for `viur cloud deploy cloudfunction`, written by `viur cloud create function` |
| `appyaml` | a file name other than `app.yaml` inside the deploy folder |
| `appyaml_substitution` | `true` replaces `$PROJECT_ID`, `$PROJECT_VERSION` and `$CLI_PROFILE` in `app.yaml` before deploying; an object adds further `"$PATTERN": "value"` pairs |
| `port`, `gunicorn_port` | forwarded to `app_server` by `viur run` |

The misspelled `appyaml_substitition` is deprecated but still read, so existing
files keep working. If a profile sets both, `appyaml_substitution` wins.

### Builds

Each entry under `builds` is one step, run in the order the file lists them. A
step that depends on another one has to come after it.

| Kind | Needs | Does |
|---|---|---|
| `npm` | `command`, optionally `source` | `npm install` and `npm run <command>` in `<sources_folder>/<source>`, without `source` in the sources folder itself |
| `pnpm` | `command`, optionally `source` | same as `npm`, using `pnpm install` and `pnpm run <command>` |
| `exec` | `command` | runs the shell command in the project root |

Three optional keys apply to all kinds: `clean` is a shell command that
`viur build clean` runs after its own cleanup, `audit` is a shell command
that `viur check` runs in the project root instead of the built-in audit
(exit code 0 passes, anything else fails the check), and `target` overrides the
folder below the deploy folder into which `viur admin|vi install`
unpacks a bundle, defaulting to the component name. `version` on a frontend
bundle entry is written by the install and update commands and shown by
`viur env`; no command reads it to decide what to install, and `update` always
installs the latest release.

`viur scriptor install` lays the tree of the scriptor bundle (`scriptor/`,
`static/scriptor/`, `static/font/` and `favicon.ico`) over the profile's
`distribution_folder`, whatever `target` says; `target` only names the folder
it removes beforehand.

The install commands look the release up at the GitHub API and write the
resolved version to `project.json` before the download starts, also for
`latest`. If the API is rate limited or unreachable, the install proceeds
unverified with a warning: a version given on the command line is then recorded
once its download succeeded, `latest` records no `version`. A release GitHub
does not know, or one without the expected archive, aborts the install.

For `npm` and `pnpm` entries, `viur build clean` deletes `node_modules` in the
source folder of the build and, if `target` is set, the `target` folder below
the deploy folder. `target` must be a plain folder name - no path separator, not
`.` or `..` - for `viur build clean` and for the install commands alike.
`viur build clean` also aborts when the deploy folder is the project directory,
when `target` is or contains the sources folder, or when a folder to delete
lies outside the project directory.

### Version placeholders

`$(name)` in the `version` string is replaced at deploy time. Available are
every other key of the resolved profile plus:

| Placeholder | Value |
|---|---|
| `$(user)` | the OS user running the deploy |
| `$(year)`, `$(month)`, `$(day)` | current date, zero-padded |
| `$(hour)`, `$(minute)`, `$(second)` | current time, zero-padded |
| `$(ref)` | short git SHA of `HEAD` |

Replacement repeats until nothing changes, so a placeholder may expand to
another placeholder.

## Scriptor scripts

`viur script` works against the Scriptor module of a deployed application: it
downloads the scripts stored there, uploads local changes and runs a script
locally with the server's session.

```
viur script configure --url https://my-app.appspot.com --username me
viur script setup             log in and persist the session
viur script pull              server -> working_dir
viur script push              working_dir -> server, asks before it overwrites
viur script push --watch      stay running and push every .py file when it changes
viur script run my_script.py
```

`viur script setup` opens the browser for the login and waits for the callback
on `127.0.0.1:60000`, or on a free port if that one is taken. This needs
viur-core 3.8.21 or newer. Ctrl+C falls back to a username and password prompt.

The connection settings and the session cookie live in
`viur_scriptor_config.json` next to `project.json`, so keep that file out of
version control; the working directory defaults to `scripts/`.

## Development

```
git clone git@github.com:viur-framework/viur-cli.git
cd viur-cli
uv sync
uv run viur --version
```

To try a checkout against a real project, install it there as an editable
dependency:

```
cd your-project
uv add --dev --editable ../viur-cli
```

Pull requests target `develop`; the rules are in [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Copyright © 2026 by Mausbrand Informationssysteme GmbH.<br>
Mausbrand and ViUR are registered trademarks of Mausbrand Informationssysteme GmbH.

This project is free software under the MIT license.<br>
Please see the LICENSE file for details.
