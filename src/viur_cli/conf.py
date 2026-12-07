import json
import re
import click
import requests
import os
import contextlib as _contextlib
import io as _io
from pathlib import Path
from .utils import echo_error, echo_fatal, echo_info
from .version import __version__ as cli_version


class ConfigNotFound(SystemExit):
    """Exit raised by :meth:`Config.load` when no parent folder holds the config file.

    Lets a caller tell "not inside a project" apart from a config file
    that exists but cannot be used; uncaught it ends the process like
    any other fatal error.
    """


class Config(dict):
    """Dict-backed JSON config file with parent-dir auto-discovery and a migration hook.

    Subclasses set :attr:`FILENAME` to the on-disk filename (e.g.
    ``project.json``) and :attr:`VERSION` to the schema version they
    expect. On instantiation the loader walks up the directory tree
    until it finds the file, reads + parses it, and runs
    :meth:`migrate` for any per-version rewrites.
    """

    FILENAME: str | None = None
    """On-disk filename to read/write (set by subclasses)."""

    VERSION: str | None = None
    """Schema version this config layer understands. Tied to the viur-cli release."""

    def __init__(self, *, path=None):
        self.path = path

        if self.VERSION:
            self["format"] = self.VERSION

        self.load()

    def load(self):
        """Walk up the directory tree to find FILENAME, then read + migrate it.

        Side effects:
            * ``os.chdir("..")`` repeatedly until ``FILENAME`` is found
              or the filesystem root is reached. The resulting cwd
              becomes the project root for all subsequent commands.
            * Aborts via ``echo_fatal`` if the file is missing, broken
              JSON, or otherwise unreadable.
            * Calls :meth:`migrate` on success so subclasses can rewrite
              older formats.
        """
        # Search in any parent folder for a project.json,
        # change working directory because subsequent commands
        # require for project root folder.

        changed = False
        while not os.path.exists(self.FILENAME):
            os.chdir("..")
            changed = True

            # a filesystem root is its own parent, whatever the platform calls it
            if (cwd := Path.cwd()) == cwd.parent:
                if self.path:
                    self.save()
                    self.load()
                    return
                else:
                    echo_error(f"{self.FILENAME} not found - please check if you are in the right folder.")
                    raise ConfigNotFound(1)

        if changed:
            echo_info(f"Project root is {os.getcwd()}")

        try:
            with open(self.FILENAME, "r") as f:
                self.path = os.getcwd()
                self.update(json.loads(f.read()))

        except FileNotFoundError:
            echo_fatal(f"Can't open {self.FILENAME} for reading")

        except json.decoder.JSONDecodeError as e:
            echo_fatal(
                f"The configuration in {self.FILENAME} contains invalid JSON: {str(e)}. Please verify right syntax."
            )

        self.migrate()

    def migrate(self):
        """Hook for subclasses to rewrite older format versions in place."""
        pass

    def save(self):
        """Persist the current dict back to FILENAME as pretty-printed JSON."""
        os.chdir(self.path)
        with open(self.FILENAME, "w") as f:
            json.dump(self, f, indent=4)
            f.write("\n")


_DEPRECATED_INSTALL_COMMAND = re.compile(r"\bviur package install (admin|scriptor|vi)(?=\s|$)")
_DEPRECATED_INSTALL_ALL_COMMAND = re.compile(r"viur\s+package\s+install\s+all(?:\s+latest(?:\s+(?P<profile>\S+))?)?")


def _migrate_install_command(command: str) -> str:
    """Translate a stored ``viur package install ...`` build command into the current command form.

    ``viur package install <component>`` becomes ``viur <component> install``
    wherever it occurs in the command. ``viur package install all`` becomes
    ``viur admin install && viur scriptor install``, but only when it is the
    whole command and names no version other than ``latest``: the old form
    ignored the version, and two chained commands cannot be spliced into a
    longer shell line without changing its meaning. Everything else is
    returned unchanged.

    :param command: The ``command`` of a build entry.
    :return: The command to store.
    """
    if match := _DEPRECATED_INSTALL_ALL_COMMAND.fullmatch(command.strip()):
        arguments = f" latest {profile}" if (profile := match["profile"]) else ""
        return f"viur admin install{arguments} && viur scriptor install{arguments}"
    return _DEPRECATED_INSTALL_COMMAND.sub(r"viur \1 install", command)


class ProjectConfig(Config):
    FILENAME = "project.json"
    VERSION = "2.0.0"

    def __init__(self):
        self["default"] = {}
        super().__init__()

    def get_profile(self, profile):
        """Return the merged config for `profile` (default overlaid with profile-specific keys).

        Args:
            profile: A profile key from ``project.json``. Must not be
                ``"format"`` (reserved for the schema version field).

        Aborts via ``echo_fatal`` on an unknown profile name.
        """
        if profile == "format":
            echo_fatal("Your profile can not be named 'Format' ")
        if profile not in self:
            echo_fatal(f"{profile!r} is not a valid profile name")
        return self["default"].copy() | self[profile]

    def find_key(self, dictionary, target_key, target, keep=False):
        if target_key in dictionary:
            if keep:
                value = dictionary[target_key]
            else:
                value = dictionary.pop(target_key)
            if not target:
                self[target_key] = value
            else:
                self.setdefault(target, {})[target_key] = value
        else:
            for value in list(dictionary.values()):
                if isinstance(value, dict):
                    self.find_key(value, target_key, target, keep=keep)

    def remove_key(self, dictionary, target_key):
        if target_key in dictionary:
            del dictionary[target_key]

        for value in list(dictionary.values()):
            if isinstance(value, dict):
                self.remove_key(value, target_key)

    def migrate(self):

        if "application_name" not in self["default"]:
            self.find_key(self, target_key="application_name", target="default", keep=True)
            if "application_name" in self:
                del self["application_name"]

        if "version" not in self["default"]:
            self.find_key(self, target_key="version", target="default", keep=True)
            # Fail Safe
            if "version" in self:
                del self["version"]
        self.remove_key(self, target_key="core")

        if old_format := self["default"].get("format"):
            self["format"] = old_format
            del self["default"]["format"]

        if self["format"] not in ["1.0.0", "1.0.1", "1.1.0", "1.1.1", "1.2.0", self.VERSION]:
            echo_fatal(f"Invalid format version {self['format']!r} in {self.FILENAME}, you have to fix it manually")

        # Version 1.0.1
        if (pyodide_version := self["default"].get("pyodide")) and pyodide_version.startswith("v"):
            self["default"]["pyodide"] = pyodide_version[1:]  # remove v prefix

        if not self.get("cli-version"):
            print_changelog_from_github("viur-framework", "viur-cli", None)
            self["cli-version"] = cli_version

        elif self.get("cli-version") != cli_version:
            print_changelog_from_github("viur-framework", "viur-cli", self.get("cli-version"))
            self["cli-version"] = cli_version

        if self["format"] == "1.0.0":
            self["format"] = "1.0.1"

        # Version 1.1.1
        if self["format"] == "1.1.0":
            self["format"] = "1.1.1"
            builds = self["default"].get("builds", {}).copy()
            for k, v in builds.items():
                if builds[k]["kind"] == "script":
                    builds[k]["kind"] = "exec"
            self["default"]["builds"] = builds

        # Check if Builds is in the project.json
        if "builds" not in self["default"].keys():
            self["default"]["builds"] = {}

        if self["format"] == "1.1.1":
            self["format"] = "2.0.0"
            format_version_updated = True
        else:
            format_version_updated = False

        for entry in ("admin", "scriptor", "vi"):
            if entry in self["default"]:
                version_value = self["default"][entry].lstrip("v")
                self["default"]["builds"][entry] = {
                    "command": f"viur {entry} install",
                    "kind": "exec",
                    "version": version_value,
                }
                del self["default"][entry]

        # `viur package install <component>` is deprecated; version and profile keep their position
        for profile in self.values():
            builds = profile.get("builds") if isinstance(profile, dict) else None
            for build in builds.values() if isinstance(builds, dict) else ():
                if isinstance(build, dict) and isinstance(command := build.get("command"), str):
                    build["command"] = _migrate_install_command(command)

        if format_version_updated:
            response = click.prompt(
                text="Do you want to enforce use of admin only? (yes/no/keep)",
                type=click.Choice(["yes", "no", "keep"]),
                default="yes",
            )

            if response == "yes":
                self["default"]["builds"].pop("vi", None)
                echo_info("You are using the ViUR Admin")
            elif response == "no":
                self["default"]["builds"].pop("admin", None)
                echo_info("You are using the Vi Administration")

        # Compared with the file, not with the state at the start of migrate(): keys the file lacks count too.
        with open(self.FILENAME, "r") as f:
            stored = json.load(f)

        if self != stored:
            self.save()


def print_changelog_from_github(user, repo, last_version):
    """Print the GitHub release notes published since `last_version`.

    Reads the public releases API of ``{user}/{repo}`` (newest first) and
    prints name and body of every release down to, but excluding, the tag
    ``v{last_version}``. On a fresh install (``last_version is None``) only
    the latest release is printed. Network or API errors are reported via
    ``echo_error`` and never abort the command.
    """
    url = f"https://api.github.com/repos/{user}/{repo}/releases?per_page=20"
    try:
        response = requests.get(url, headers={"Accept": "application/vnd.github+json"}, timeout=10)
        response.raise_for_status()
        releases = response.json()
    except (requests.RequestException, ValueError) as e:
        echo_error(f"Unable to fetch the release notes: {e}")
        return

    echo_info(f"It seems you have updated your viur-cli!\n Release notes: https://github.com/{user}/{repo}/releases")

    for release in releases:
        if last_version is not None and release["tag_name"].lstrip("v") == last_version:
            break
        click.echo(f"\n## {release['name'] or release['tag_name']}\n")
        click.echo((release["body"] or "").strip())
        if last_version is None:
            break


class ScriptorConfig(Config):
    """Persistent settings for `viur script` (base URL, username, working dir, cookies)."""

    # TODO: merge with the project-level Config layout
    FILENAME = "viur_scriptor_config.json"
    DEFAULT_BASE_URL = "http://localhost:8080"
    DEFAULT_WORKING_DIR = "scripts/"

    def __init__(self, **kwargs):
        self.update(
            {
                "base_url": self.DEFAULT_BASE_URL,
                "working_dir": self.DEFAULT_WORKING_DIR,
                "cookies": {},
            }
        )
        super().__init__(**kwargs)


class _UnusableConfig:
    """Stand-in for a config whose file exists but could not be loaded.

    Importing the module must not fail, so that the help of every command
    stays reachable. Any use of the object - attribute, item or membership
    access, iteration, truth test - prints what the loader reported and
    exits with status 1.

    :param reason: The output the loader produced before it gave up.
    """

    def __init__(self, reason: str):
        self._reason = reason

    def _abort(self, *args):
        click.echo(self._reason, nl=False)
        raise SystemExit(1)

    __getattr__ = __getitem__ = __setitem__ = __delitem__ = __contains__ = __iter__ = __len__ = _abort


def _load_config(factory):
    """Create a config without letting it print or end the process.

    :param factory: Callable returning the loaded config.
    :return: The config, or an :class:`_UnusableConfig` if loading was fatal.
    :raises ConfigNotFound: If there is no config file, i.e. no project.
    """
    output = _io.StringIO()
    try:
        with _contextlib.redirect_stderr(output), _contextlib.redirect_stdout(output):
            return factory()
    except ConfigNotFound:
        raise
    except SystemExit:
        return _UnusableConfig(output.getvalue())


# Create specific configs.
# v3 transitional patch: both are loaded at import time. Outside a viur project
# that must not fail or print anything, so the import also works for commands
# that need no project (e.g. `viur --help`, `viur create`); `config` is None
# then. A project file that exists but cannot be used does not fail the import
# either, it fails the first command that touches the config. The proper fix
# (lazy / dataclass config) is deferred to a later branch.
_cwd = os.getcwd()
try:
    config = _load_config(ProjectConfig)
    if isinstance(config, _UnusableConfig):
        scriptor_config = config
    else:
        scriptor_config = _load_config(lambda: ScriptorConfig(path=config.path))
except ConfigNotFound:
    # the lookup walked up to `/`; return to where the user called us (e.g. for `viur create`)
    os.chdir(_cwd)
    config = None
    scriptor_config = None
