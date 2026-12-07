import contextlib
import itertools
import json
from pathlib import Path
import re
import sys
import threading
import time

import click
import requests
import shutil
import subprocess

from .conf import config
from .cli import cli
from . import utils
from .utils import echo_warning, echo_error, echo_fatal


def get_user_info():
    """Fetch the gcloud-authenticated user's profile via Google's userinfo endpoint."""
    gcloud_auth_process = subprocess.run(
        ["gcloud", "auth", "application-default", "print-access-token"],
        capture_output=True,
        text=True,
        check=True,
    )
    auth_token = gcloud_auth_process.stdout.strip()

    response = requests.get(
        "https://www.googleapis.com/oauth2/v1/userinfo",
        params={"alt": "json"},
        headers={"Authorization": f"Bearer {auth_token}"},
        timeout=10,
    )
    response.raise_for_status()
    return response.json()


@cli.command(context_settings={"ignore_unknown_options": True})
@click.argument("profile", default="default")
@click.argument("additional_args", nargs=-1)
def run(profile, additional_args):
    """Start the application locally via app_server (requires `gcloud auth application-default login`).

    Resolves ``application_name`` from the profile and forwards
    ``--appyaml``, ``--port`` and ``--gunicorn_port`` to ``app_server``
    if they are set.
    """
    try:
        echo_warning(f"You are using the development Server with your default account: {get_user_info()['email']}")
    except Exception:
        echo_fatal(
            "It seems you are not Using an appropriate account. "
            "Please install the 'gcloud' tool or Log in with an appropriate account."
        )

    conf = config.get_profile(profile)
    additional_args = list(additional_args)

    if appyaml := conf.get("appyaml"):
        additional_args.append(f"--appyaml={appyaml}")
    if conf.get("port"):
        additional_args.append(f"--port={conf['port']}")
    if conf.get("gunicorn_port"):
        additional_args.append(f"--gunicorn_port={conf['gunicorn_port']}")

    utils.system(f"app_server -A={conf['application_name']} {conf['distribution_folder']} {' '.join(additional_args)}")


@cli.command()
@click.argument("profile", default="default")
def env(profile):
    """Print the project format, the build versions of PROFILE and the versions of the tools used for ViUR."""

    valid_icon = "\U00002714"
    failed_icon = "\U0000274c"

    conf = config.get_profile(profile)
    click.echo("Project Info:\n--------------------------------")
    try:
        click.echo(f"format: {config['format']}")
        for entry, build in conf["builds"].items():
            click.echo(f"\n {entry}: {build.get('version', '-')} ")

    except Exception as e:
        echo_error("Error while collecting viur info")

        echo_error(str(e))
    click.echo("\nCurrent Environment:\n--------------------------------")

    # viur-cli
    if shutil.which("viur"):
        app_server_version = subprocess.check_output(["viur", "--version"]).decode("utf-8")
        click.echo(f"{valid_icon} {app_server_version}")
    else:
        click.echo(f"{failed_icon} ViUR-CLI")

    # app_server
    if shutil.which("app_server"):
        app_server_version = subprocess.check_output(["app_server", "-V"]).decode("utf-8")
        click.echo(f"{valid_icon} {app_server_version}")
    else:
        click.echo(f"{failed_icon} app_server")

    # git
    if shutil.which("git"):
        git_version = subprocess.check_output(["git", "--version"]).decode("utf-8")
        click.echo(f"{valid_icon} {git_version}")
    else:
        click.echo(f"{failed_icon} git")

    # python3
    if shutil.which("python3"):
        npm_version = subprocess.check_output(["python3", "-V"]).decode("utf-8")
        click.echo(f"{valid_icon} python3 > {npm_version}")
    else:
        click.echo(f"{failed_icon} python3")

    # python
    if shutil.which("python"):
        npm_version = subprocess.check_output(["python", "-V"]).decode("utf-8")
        click.echo(f"{valid_icon} python > {npm_version}")
    else:
        click.echo(f"{failed_icon} python")

    # python3
    if shutil.which("pyenv"):
        pyenv_version = subprocess.check_output(["pyenv", "--version"]).decode("utf-8")
        click.echo(f"{valid_icon} {pyenv_version}")
    else:
        click.echo(f"{failed_icon} pyenv")

    # npm
    if shutil.which("npm"):
        npm_version = subprocess.check_output(["npm", "-v"]).decode("utf-8")
        click.echo(f"{valid_icon} npm {npm_version}")
    else:
        click.echo(f"{failed_icon} npm")

    # node
    if shutil.which("node"):
        npm_version = subprocess.check_output(["node", "-v"]).decode("utf-8")
        click.echo(f"{valid_icon} node {npm_version}")
    else:
        click.echo(f"{failed_icon} node")

    # pnpm
    if shutil.which("pnpm"):
        npm_version = subprocess.check_output(["pnpm", "-v"]).decode("utf-8")
        click.echo(f"{valid_icon} pnpm {npm_version}")
    else:
        click.echo(f"{failed_icon} pnpm (optional)")

    # gcloud
    if shutil.which("gcloud"):
        gcloud_version = subprocess.check_output(["gcloud", "-v"]).decode("utf-8").split("\n\n")[0]
        versionList = []
        for line in gcloud_version.split("\n"):
            if not line:
                continue
            if not line.startswith("Google Cloud SDK"):
                line = " - " + line
            versionList.append(line)
        versionString = "\n".join(versionList)
        click.echo(f"{valid_icon} {versionString}")
    else:
        click.echo(f"{failed_icon} gcloud")

    click.echo("\nYour default gcloud user Info:\n--------------------------------")
    try:
        user_info = get_user_info()
    except Exception as e:
        # Only the error type: the request carries an access token.
        echo_error(f"Not available ({type(e).__name__}) - is gcloud installed and logged in?")
    else:
        for k, v in user_info.items():
            click.echo(f"{k}: {v}")


@cli.command()
@click.argument("profile", default="default")
@click.option("--dev", "-d", is_flag=True, default=False, help="Accepted for compatibility, without effect")
def check(profile, dev):
    """Audit Python (pip-audit) and npm/pnpm (npm/pnpm audit) dependencies for known vulnerabilities.

    The requirements file and the builds to audit are taken from PROFILE.
    The result is printed only: the command always ends with exit code 0.
    """

    if do_checks(dev, profile=profile):
        utils.echo_info("\U00002714 No vulnerabilities found.")


@contextlib.contextmanager
def _spinner(message):
    """Show an animated spinner next to ``message`` until the block exits.

    No-op (prints the message once) when stdout is not a TTY so CI logs
    stay clean.
    """
    styled = click.style(message, fg="cyan")
    if not sys.stdout.isatty():
        click.echo(styled)
        yield
        return

    done = threading.Event()

    def spin():
        for ch in itertools.cycle("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"):
            if done.is_set():
                break
            sys.stdout.write(f"\r{styled} {click.style(ch, fg='cyan')}")
            sys.stdout.flush()
            time.sleep(0.1)

    t = threading.Thread(target=spin, daemon=True)
    t.start()
    try:
        yield
    finally:
        done.set()
        t.join()
        # Leave the message in place; swap the spinner glyph for a check mark.
        sys.stdout.write(f"\r{styled} {click.style('✓', fg='cyan')}\n")
        sys.stdout.flush()


def _pnpm_audit_is_reliable() -> bool:
    """Tell whether the installed pnpm reports advisories correctly.

    pnpm before 11.28.13 (11.x line) and before 12.22.0 can report advisories
    as clean. An unreadable version counts as unreliable.

    :return: ``True`` when ``pnpm audit`` can be trusted.
    """
    result = subprocess.run(["pnpm", "--version"], capture_output=True, text=True)
    if not (match := re.match(r"(\d+)\.(\d+)\.(\d+)", result.stdout.strip())):
        return False
    version = tuple(int(part) for part in match.groups())
    return version >= (12, 22, 0) or (11, 28, 13) <= version < (12, 0, 0)


def do_checks(dev: bool = True, profile: str = "default") -> bool:
    """Run Python (pip-audit) and npm/pnpm (npm/pnpm audit) vulnerability scans.

    The Python scan covers ``requirements.txt`` in the ``distribution_folder``
    of ``profile`` as it is on disk; the file has to be pinned and fully
    hashed, which is what ``viur update requirements`` writes. It is neither
    regenerated nor resolved through pip. The npm/pnpm scan covers the builds
    of ``profile``; a build with an ``audit`` key runs that shell command
    instead of the built-in audit and fails the check on any non-zero exit.

    Outside a ViUR project there is nothing to audit: both scans are skipped
    and the check passes.

    :param dev: Reserved for future filtering between dev/prod-only deps.
        Currently unused but kept on the signature for caller compatibility.
    :param profile: Profile key from ``project.json`` whose requirements
        file and builds are audited.
    :return: ``True`` when no vulnerabilities were found across either scan,
        ``False`` if at least one was reported or a scan could not be
        completed (``uvx``, npm or pnpm missing, pnpm too old, requirements
        file missing or not fully hashed, audit failed or printed an
        unreadable report).
    """
    has_vulnerabilities = False

    if config is None:
        click.echo("\n\n" + "=" * 60)
        click.echo("No project.json found - skipping npm/pnpm audit and pip-audit")
        click.echo("=" * 60)
        return True

    conf = config.get_profile(profile)
    requirements_file = Path(conf["distribution_folder"]) / "requirements.txt"

    # --- Python vulnerability check via pip-audit (PyPA tool, OSV data) ---
    try:
        with _spinner("Scanning Python dependencies (pip-audit)"):
            result = subprocess.run(
                # Without `-r` pip-audit audits the throwaway environment uvx runs it in.
                # `--disable-pip` takes the pins as they are instead of resolving (and building) them.
                [
                    "uvx",
                    "pip-audit",
                    "--format",
                    "json",
                    "--vulnerability-service",
                    "osv",
                    "--disable-pip",
                    "-r",
                    str(requirements_file),
                ],
                capture_output=True,
                text=True,
            )
    except FileNotFoundError:
        # Python dependencies that cannot be audited must not pass as clean.
        has_vulnerabilities = True
        echo_error("uvx not found - cannot audit Python dependencies")
    else:
        # pip-audit returncode: 0 = no vulns, 1 = vulns found, anything else = real error.
        if result.returncode not in (0, 1):
            has_vulnerabilities = True
            echo_error(f"pip-audit failed (exit {result.returncode}): {(result.stderr or result.stdout)[:500]}")
        else:
            try:
                data = json.loads(result.stdout)
                # A report without a dependency list says nothing about what was audited.
                if not isinstance(data, dict) or not isinstance(data.get("dependencies"), list):
                    raise ValueError("report has no dependency list")
            except ValueError as e:
                has_vulnerabilities = True
                # pip-audit also exits 1 with empty stdout when it rejects the requirements file.
                echo_error(f"pip-audit could not audit {requirements_file}: {e}")
                echo_error(f"Output (truncated): {(result.stderr or result.stdout)[-500:]}")
                echo_error(
                    f"If the file is missing or not fully hashed, run `viur update requirements {profile}` first."
                )
            else:
                deps = data["dependencies"]
                vuln_deps = [d for d in deps if d.get("vulns")]
                total_vulns = sum(len(d["vulns"]) for d in vuln_deps)

                click.echo("\n\n" + "=" * 60)
                click.echo("Python Security Scan Results (pip-audit, OSV)")
                click.echo("=" * 60)
                click.echo(f"Total Packages:         {len(deps)}")
                click.echo(f"Vulnerable Packages:    {len(vuln_deps)}")
                click.echo(f"Total Vulnerabilities:  {total_vulns}")
                click.echo("=" * 60)

                if vuln_deps:
                    has_vulnerabilities = True
                    click.echo(
                        f"Run `uvx pip-audit --vulnerability-service osv --disable-pip -r {requirements_file}` "
                        "for per-package detail."
                    )
                click.echo()

    # --- npm / pnpm vulnerability check ---
    builds = conf.get("builds", {})
    sources_folder = conf.get("sources_folder", "./sources")

    # Collect all npm/pnpm builds. Empty `source` is valid and means
    # "audit at the sources_folder root" (workspace root).
    npm_builds = []
    custom_audits = []
    for build_name, build_config in builds.items():
        if audit_cmd := build_config.get("audit"):
            custom_audits.append((build_name, audit_cmd))
            continue
        if (tool := build_config.get("kind")) not in ("npm", "pnpm"):
            continue
        source_path = build_config.get("source") or ""
        audit_path = f"{sources_folder}/{source_path}".rstrip("/") if source_path else sources_folder
        npm_builds.append({"name": build_name, "path": audit_path, "tool": tool})

    for build_name, audit_cmd in custom_audits:
        utils.echo_info(f"Auditing {build_name}: {audit_cmd}")
        # Exit code is the whole contract: 0 is clean, anything else fails the check.
        if (exit_code := subprocess.run(audit_cmd, shell=True).returncode) != 0:
            has_vulnerabilities = True
            echo_error(f"Audit of {build_name} failed or reported vulnerabilities (exit {exit_code})")

    if not npm_builds and not custom_audits:
        click.echo("\n\n" + "=" * 60)
        click.echo("No npm/pnpm builds found in config - skipping npm/pnpm audit")
        click.echo("=" * 60)

    for build in npm_builds:
        tool = build["tool"]
        # A configured build that cannot be audited must not pass as clean.
        if not shutil.which(tool):
            has_vulnerabilities = True
            echo_error(f"{tool} not found - cannot audit {build['name']}")
            continue

        try:
            if tool == "pnpm" and not _pnpm_audit_is_reliable():
                has_vulnerabilities = True
                echo_error(
                    f"pnpm is too old to audit {build['name']}: needs 11.28.13 / 12.22.0 or newer, "
                    "older versions can report advisories as clean"
                )
                continue

            npm_audit_dir = build["path"]

            with _spinner(f"Scanning {tool} dependencies ({build['name']})"):
                npm_result = subprocess.run(
                    [tool, "audit", "--json"],
                    capture_output=True,
                    text=True,
                    cwd=npm_audit_dir,
                )

            npm_data = json.loads(npm_result.stdout, strict=False)

            metadata = npm_data.get("metadata", {})
            vuln_counts = metadata.get("vulnerabilities")
            if not vuln_counts or not isinstance(vuln_counts, dict):
                # No counts: the audit itself failed (no lockfile, registry unreachable, ...).
                has_vulnerabilities = True
                output = (npm_result.stderr or npm_result.stdout)[:500]
                echo_error(f"{tool} audit failed for {build['name']} (exit {npm_result.returncode}): {output}")
                continue

            severities = ("critical", "high", "moderate", "low", "info")

            # npm reports a "total" and dependencies as {"total": n, ...};
            # pnpm has no "total" and its overall count in "totalDependencies".
            total_npm_vulns = vuln_counts.get("total", sum(vuln_counts.get(k, 0) for k in severities))
            dependencies = metadata.get("dependencies", 0)
            if isinstance(dependencies, dict):
                dependencies = dependencies.get("total", 0)
            else:
                dependencies = metadata.get("totalDependencies", dependencies)

            if total_npm_vulns > 0:
                has_vulnerabilities = True

            # Display scan summary
            click.echo("\n\n" + "=" * 60)
            click.echo(f"{tool} Security Scan Results - {build['name']}")
            click.echo("=" * 60)
            click.echo(f"Build Path:             {npm_audit_dir}")
            click.echo(f"Total Dependencies:     {dependencies}")
            click.echo(f"Total Vulnerabilities:  {total_npm_vulns}")
            for severity in severities:
                click.echo(f"  {severity.capitalize() + ':':<22}{vuln_counts.get(severity, 0)}")
            click.echo("=" * 60)

            if total_npm_vulns > 0:
                click.echo(f"Run `{tool} audit` in {build['path']} for per-package detail.")
            click.echo()

        except FileNotFoundError:
            has_vulnerabilities = True
            echo_warning(f"{tool} audit directory not found: {build['path']}")
        except json.JSONDecodeError as e:
            has_vulnerabilities = True
            echo_error(f"Error parsing {tool} audit output for {build['name']}: {e}")
        except Exception as e:
            has_vulnerabilities = True
            echo_error(f"Unexpected error during {tool} security check for {build['name']}: {e}")

    return not has_vulnerabilities
