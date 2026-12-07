import os
import shutil
import tempfile
import urllib.request
import zipfile
import click
import requests
from .conf import config
from pathlib import Path, PurePosixPath, PureWindowsPath
from .cli import cli
from .utils import echo_success, echo_fatal, echo_info, echo_warning

REPOS = {
    "vi": ("viur-framework/viur-vi", "viur-vi.zip"),
    "admin": ("viur-framework/vi-admin", "viur-vi.zip"),
    "scriptor": ("viur-framework/viur-scriptor", "source.zip"),
}

_API_TIMEOUT = 10
"""Seconds the GitHub API may take to connect or to send data before the lookup is given up."""


def _is_rate_limited(response: requests.Response) -> bool:
    """Tell whether GitHub refused an API request because a request quota is used up.

    GitHub answers 429, or 403 together with ``X-RateLimit-Remaining: 0``
    (primary limit) or a ``Retry-After`` header (secondary limit). A 403
    without either is a refusal for another reason.

    :param response: The answer of the GitHub API.
    :return: ``True`` if repeating the request later could succeed.
    """
    if response.status_code == 429:
        return True
    return response.status_code == 403 and (
        response.headers.get("X-RateLimit-Remaining") == "0" or "Retry-After" in response.headers
    )


def get_version_info(software: str, version: str, profile: str = "default") -> tuple[str | None, str]:
    """Resolve a version label into a concrete `(version, download_url)` tuple.

    Calls the GitHub Releases API to validate that the requested tag
    exists and to translate ``"latest"`` into the corresponding semver.
    On success, also writes the resolved version into ``project.json``
    under ``builds[<software>]`` so subsequent installs are reproducible:
    into the profile's own ``builds`` if it defines any (they replace the
    default ones), into ``default.builds`` otherwise.

    When the lookup is impossible - the API cannot be reached or the
    request quota is used up - the release is not validated: a warning
    is printed, ``project.json`` stays untouched and the returned URL
    points to the release as requested; the caller stores an explicitly
    requested version once its download succeeded. Aborts via ``echo_fatal``,
    without touching ``project.json``, when GitHub answers with any
    other error (e.g. unknown release), with something unreadable, or
    describes a release that lacks the archive to download.

    Args:
        software: One of the keys in :data:`REPOS` (``vi``, ``admin``,
            ``scriptor``).
        version: A semver string (with or without a leading ``v``) or
            the literal ``"latest"``.
        profile: Profile from ``project.json`` the installation is for.

    Returns:
        Tuple ``(real_version, download_url)``; ``real_version`` is the
        release as GitHub names it (e.g. ``"v4.0.8"``), or ``None`` if
        the release could not be validated.
    """
    repo, download_name = REPOS[software]

    if version.startswith("v"):
        echo_info('Version should be provided without a leading "v"!')
        version = version[1:]  # normalize it!

    if not version:
        echo_fatal(f"The {software} version must not be empty")

    if version == "latest":
        url = f"https://api.github.com/repos/{repo}/releases/latest"
    else:
        url = f"https://api.github.com/repos/{repo}/releases/tags/v{version}"

    try:
        req = requests.get(url, timeout=_API_TIMEOUT)
        unverifiable = f"{req.status_code} {req.reason}" if not req.ok and _is_rate_limited(req) else None
    except (requests.ConnectionError, requests.Timeout) as e:
        unverifiable = str(e)
    except requests.RequestException as e:
        echo_fatal(f"Error while fetching version info from {url}: {e}")

    if unverifiable:
        echo_warning(f"Unable to verify the {software} version ({unverifiable}). Downloading {version} unverified.")
        if version == "latest":
            return None, f"https://github.com/{repo}/releases/latest/download/{download_name}"
        return None, f"https://github.com/{repo}/releases/download/v{version}/{download_name}"

    if not req.ok:
        echo_fatal(f"Error while fetching version info from {url}: {req.status_code} {req.reason}")

    try:
        release = req.json()
        real_version: str = release["name"]
        if not (version_str := real_version.lstrip("v")):
            raise ValueError("release without a name")
        assets = [asset["name"] for asset in release["assets"]]
    except (ValueError, LookupError, TypeError, AttributeError):
        echo_fatal(f"Unexpected answer from {url}")

    if download_name not in assets:
        echo_fatal(f"Release {real_version} of {repo} does not provide {download_name}")

    # It's a validated and real existing version, so save it the project.json if necessary!
    _store_version(software, version_str, profile, pinned=version != "latest")

    download_url = f"https://github.com/{repo}/releases/download/{real_version}/{download_name}"

    return real_version, download_url


def _store_version(software: str, version: str, profile: str, pinned: bool) -> None:
    """Save the installed version of a component into ``project.json``.

    :param software: The installed component.
    :param version: The installed version, without a leading ``v``.
    :param profile: Profile the installation is for.
    :param pinned: Whether a newly created build entry reinstalls exactly this version.
    """
    section = profile if "builds" in config[profile] else "default"
    builds = config[section]["builds"]

    if software not in builds:
        arguments = [version] if pinned else []
        if section != "default":
            # the profile follows the version on the command line, so both have to be spelled out
            arguments = [version if pinned else "latest", profile]
        builds[software] = {
            "kind": "exec",
            "command": " ".join([f"viur {software} install", *arguments]),
        }

    if builds[software].get("version") != version:
        builds[software]["version"] = version
        config.save()


_DEPRECATION_REMOVED_IN = "v4.0"


def _run_op(operation: str, component: str, profile: str, version: str = "latest") -> None:
    """Shared dispatch for the package install/update commands.

    Used by the deprecated ``viur package …`` command as well as the new
    ``viur admin/vi/scriptor …`` command groups so both paths exercise
    the exact same install logic.

    Args:
        operation: Either ``"install"`` or ``"update"``.
        component: ``vi``, ``admin``, ``scriptor``, or ``all``. ``all``
            on ``install`` covers admin + scriptor (vi must be requested
            explicitly); on ``update`` it iterates every entry in the
            profile's ``builds``.
        profile: Profile name from ``project.json``.
        version: Used only for single-component installs. Defaults to
            ``"latest"``.

    The install folder below ``distribution_folder`` defaults to the
    component name and can be overridden per build via
    ``builds.<component>.target`` in ``project.json``. For scriptor,
    ``target`` only names the folder removed beforehand; the files land in
    the layout of the archive below ``distribution_folder``.
    """
    conf = config.get_profile(profile)
    handlers = {"vi": _install_vi, "admin": _install_admin, "scriptor": _install_scriptor}

    def perform(comp: str, ver: str) -> None:
        target = conf.get("builds", {}).get(comp, {}).get("target", comp)
        # target ends up in shutil.rmtree(); only a plain folder name is allowed
        if not isinstance(target, str) or not target or target in (".", "..") or Path(target).name != target:
            echo_fatal(f"builds.{comp}.target must be a plain folder name, got {target!r}")
        if operation == "install":
            handlers[comp](ver, target=target, profile=profile)
        else:  # update
            handlers[comp](version="latest", target=target, profile=profile)

    if component == "all":
        if operation == "update":
            for build in conf["builds"]:
                if build in handlers:
                    perform(build, "latest")
        else:
            # The new admin replaces vi by default — vi only on explicit install.
            for build in ["admin", "scriptor"]:
                perform(build, "latest")
    else:
        perform(component, version)


@cli.command()
@click.argument("operation", type=click.Choice(["update", "install"]))
@click.argument("component", type=click.Choice(["vi", "admin", "scriptor", "all"]))
@click.argument("version", default="latest")
@click.argument("profile", default="default")
def package(operation, component, profile, version):
    """[DEPRECATED] Use 'viur <component> <operation>' instead.

    The 'viur package …' surface is kept for backwards compatibility and
    will be removed in v4.0. Prefer 'viur admin install', 'viur scriptor
    update', etc. The component 'all' has no successor: run the commands
    per component.
    """
    new_form = f"viur {component} {operation}" + (
        f" {version}" if operation == "install" and version != "latest" else ""
    )
    click.echo(
        click.style(
            f"⚠ DEPRECATED: 'viur package {operation} {component}' will be removed in {_DEPRECATION_REMOVED_IN}. "
            f"Use '{new_form}' instead.",
            fg="yellow",
        ),
        err=True,
    )
    _run_op(operation, component, profile, version)


# ---- New semantic command groups ---------------------------------------


@cli.group()
def admin():
    """Manage the admin Vue.js CMS bundle."""


@admin.command(name="install")
@click.argument("version", default="latest")
@click.argument("profile", default="default")
def admin_install(version, profile):
    """Install or replace admin at the given version (default: latest)."""
    _run_op("install", "admin", profile, version)


@admin.command(name="update")
@click.argument("profile", default="default")
def admin_update(profile):
    """Update admin to the latest version."""
    _run_op("update", "admin", profile, "latest")


@cli.group()
def vi():
    """Manage the legacy 'vi' frontend bundle."""


@vi.command(name="install")
@click.argument("version", default="latest")
@click.argument("profile", default="default")
def vi_install(version, profile):
    """Install or replace vi at the given version (default: latest)."""
    _run_op("install", "vi", profile, version)


@vi.command(name="update")
@click.argument("profile", default="default")
def vi_update(profile):
    """Update vi to the latest version."""
    _run_op("update", "vi", profile, "latest")


@cli.group()
def scriptor():
    """Manage the scriptor frontend asset bundle.

    Asset-bundle install for the SPA shipped alongside admin. Not to be
    confused with ``viur script`` (which pulls/pushes Scriptor scripts
    against a deployed app).
    """


@scriptor.command(name="install")
@click.argument("version", default="latest")
@click.argument("profile", default="default")
def scriptor_install(version, profile):
    """Install or replace the scriptor frontend at the given version."""
    _run_op("install", "scriptor", profile, version)


@scriptor.command(name="update")
@click.argument("profile", default="default")
def scriptor_update(profile):
    """Update the scriptor frontend to the latest version."""
    _run_op("update", "scriptor", profile, "latest")


_DOWNLOAD_TIMEOUT = 60
"""Seconds a download may stall on connecting or on a single read before it is aborted."""


def _download(url: str, destination: Path) -> None:
    """Download `url` into the file `destination`.

    Aborts via ``echo_fatal`` when the server cannot be reached, answers
    with an error, or stalls for longer than :data:`_DOWNLOAD_TIMEOUT`.

    :param url: Address of the file to fetch.
    :param destination: File to write; an existing file is replaced.
    """
    try:
        with urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT) as response, destination.open("wb") as f:
            shutil.copyfileobj(response, f)
    except OSError as e:
        echo_fatal(f"Unable to download {url}: {e}")


_SCRIPTOR_ARCHIVE_ROOT = "deploy/"
"""Folder inside the scriptor release archive whose content belongs into the distribution folder."""


def _scriptor_members(names: list[str]) -> list[str]:
    """Select the members of a scriptor release archive that get installed.

    Only members below :data:`_SCRIPTOR_ARCHIVE_ROOT` are part of the
    installation; anything else in the archive is skipped. Aborts via
    ``echo_fatal`` when a member name is absolute or contains ``..``
    (on POSIX or Windows rules), or when the archive ships nothing below
    that folder.

    :param names: Member names as listed by the archive.
    :return: The member names to extract.
    """
    for name in names:
        for path in (PurePosixPath(name), PureWindowsPath(name)):
            if path.anchor or ".." in path.parts:
                echo_fatal(f"Refusing the scriptor archive: member {name!r} points outside the installation")

    members = [name for name in names if name.startswith(_SCRIPTOR_ARCHIVE_ROOT)]
    if not members:
        echo_fatal(f"Unexpected scriptor archive: it ships nothing below {_SCRIPTOR_ARCHIVE_ROOT!r}")
    return members


def _finish_install(software: str, real_version: str | None, version: str, profile: str) -> None:
    """Report a finished installation.

    An explicitly requested version that could not be validated is saved
    into ``project.json`` here, as its download proved the release exists.

    :param software: The installed component.
    :param real_version: The validated release, ``None`` if it could not be validated.
    :param version: The version as requested.
    :param profile: Profile the installation is for.
    """
    if real_version:
        echo_success(f"Installed {software} {real_version}")
    elif (version := version.removeprefix("v")) != "latest":
        _store_version(software, version, profile, pinned=True)
        echo_success(f"Installed {software} v{version}; the release could not be verified")
    else:
        echo_success(f"Installed {software}; its version could not be verified")


def _install_scriptor(version, target, profile):
    """Download the Scriptor frontend bundle and extract it into the deploy folder.

    The release archive brings its own tree (``scriptor/``,
    ``static/scriptor/``, ``static/font/``, ``favicon.ico``), which is
    laid over ``conf['distribution_folder']``; existing files of the
    same name are replaced.

    Args:
        version: Semver string or ``"latest"``.
        target: Subfolder name under ``conf['distribution_folder']``
            (typically ``"scriptor"``) that is removed before the new
            files are copied. The archive itself always installs into
            ``scriptor``.
        profile: Profile from ``project.json`` used to resolve
            ``distribution_folder``.
    """
    conf = config.get_profile(profile)
    dist_folder = conf["distribution_folder"]

    real_version, download_url = get_version_info("scriptor", version, profile)

    scriptor_path = Path(dist_folder, target)

    def step_label(step: int) -> str:
        if step == 1:
            return "downloading scriptor..."
        elif step == 2:
            return "extracting scriptor..."
        elif step == 3:
            return "clearing scriptor..."
        elif step == 4:
            return "success!"

    with (
        tempfile.TemporaryDirectory() as tmp_dir,
        click.progressbar([1, 2, 3, 4], label="updating scriptor...", item_show_func=step_label) as bar,
    ):
        tmp_zip_file = Path(tmp_dir, "scriptor.zip")
        # Unpacked aside first, so a broken archive leaves the existing installation alone.
        staging = Path(tmp_dir, "extracted")
        for element in bar:
            match element:
                case 1:
                    _download(download_url, tmp_zip_file)
                case 2:
                    with zipfile.ZipFile(tmp_zip_file) as zip_f:
                        zip_f.extractall(staging, members=_scriptor_members(zip_f.namelist()))
                case 3:
                    if os.path.exists(scriptor_path):
                        shutil.rmtree(scriptor_path)
                    shutil.copytree(staging / _SCRIPTOR_ARCHIVE_ROOT, dist_folder, dirs_exist_ok=True)
                case 4:
                    bar.label = "updated successful"

    _finish_install("scriptor", real_version, version, profile)


def _install_admin(version: str, target: str, profile: str = "default"):
    """Download the admin Vue.js CMS bundle and extract it into the deploy folder.

    Args:
        version: Semver string or ``"latest"``.
        target: Subfolder name under ``conf['distribution_folder']``
            (typically ``"admin"``).
        profile: Profile from ``project.json``.
    """
    conf = config.get_profile(profile)
    dist_folder = conf["distribution_folder"]

    real_version, download_url = get_version_info("admin", version, profile)

    admin_path = Path(dist_folder, target)

    def step_label(step: int) -> str:
        if step == 1:
            return "downloading admin..."
        elif step == 2:
            return "extracting new admin..."
        elif step == 3:
            return "remove old admin..."
        elif step == 4:
            return "success!"

    with (
        tempfile.TemporaryDirectory() as tmp_dir,
        click.progressbar([1, 2, 3, 4], label="updating admin...", item_show_func=step_label) as bar,
    ):
        tmp_zip_file = Path(tmp_dir, "vi-admin.zip")
        # Unpacked aside first, so a broken archive leaves the existing installation alone.
        staging = Path(tmp_dir, "extracted")
        for element in bar:
            if element == 1:
                _download(download_url, tmp_zip_file)
            elif element == 2:
                with zipfile.ZipFile(tmp_zip_file) as zip_f:
                    zip_f.extractall(staging)
            elif element == 3:
                if os.path.exists(admin_path):
                    shutil.rmtree(admin_path)
                admin_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(staging, admin_path)
            elif element == 4:
                bar.label = "updated successful"

    _finish_install("admin", real_version, version, profile)


def _install_vi(version, target, profile):
    """Download the legacy `vi` frontend bundle and extract it into the deploy folder.

    Args:
        version: Semver string or ``"latest"``.
        target: Subfolder name under ``conf['distribution_folder']``
            (typically ``"vi"``).
        profile: Profile from ``project.json``.
    """

    conf = config.get_profile(profile)
    dist_folder = conf["distribution_folder"]

    real_version, download_url = get_version_info("vi", version, profile)

    vi_path = Path(dist_folder, target)

    def step_label(step: int) -> str:
        if step == 1:
            return f"downloading {version} vi..."
        elif step == 2:
            return "extracting new vi..."
        elif step == 3:
            return "remove old vi..."
        elif step == 4:
            return "success!"

    with (
        tempfile.TemporaryDirectory() as tmp_dir,
        click.progressbar([1, 2, 3, 4], label="updating vi...", item_show_func=step_label) as bar,
    ):
        tmp_zip_file = Path(tmp_dir, "vi.zip")
        # Unpacked aside first, so a broken archive leaves the existing installation alone.
        staging = Path(tmp_dir, "extracted")
        for element in bar:
            if element == 1:
                _download(download_url, tmp_zip_file)
            elif element == 2:
                with zipfile.ZipFile(tmp_zip_file) as zip_f:
                    zip_f.extractall(staging)
            elif element == 3:
                if os.path.exists(vi_path):
                    shutil.rmtree(vi_path)
                vi_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(staging, vi_path)
            elif element == 4:
                bar.label = "updated successful"

    _finish_install("vi", real_version, version, profile)
