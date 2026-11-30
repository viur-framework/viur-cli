"""Build pipeline for ViUR projects: orchestrates npm, pnpm and exec build steps."""

import click
import os
import shlex
from pathlib import Path
from .conf import config
from .cli import cli
from . import utils


def _build(conf, name, build_cfg, additional_args):
    """Run a single build entry from a profile's `builds` section.

    Args:
        conf: Resolved profile configuration.
        name: The build entry's key (used only for log output).
        build_cfg: The build entry itself. Required keys depend on
            ``kind``:

            * ``kind == "npm"`` / ``"pnpm"`` — needs ``command`` (the name of
              the ``package.json`` script to run); ``source`` (relative to
              ``conf['sources_folder']``) defaults to the sources
              folder itself.
            * ``kind == "exec"`` — needs ``command`` (a shell string
              executed verbatim).

        additional_args: Extra args passed to the build callable.
            Currently ignored by both kinds — kept for forward
            compatibility.

    Aborts (via ``echo_fatal``) on an unknown ``kind``.
    """
    utils.echo_info(f"""- {build_cfg["kind"]} {name}""")
    match build_cfg["kind"]:
        case "npm" | "pnpm" as tool:
            # An empty path would leave a bare "cd", and that changes into $HOME.
            source_dir = os.path.join(conf["sources_folder"], build_cfg.get("source") or "") or "."
            utils.system(
                " && ".join(
                    (
                        f"cd {shlex.quote(source_dir)}",
                        f"{tool} install",
                        f"{tool} run {build_cfg['command']}",
                    )
                )
            )

        case "exec":
            utils.system(build_cfg["command"])

        case other:
            utils.echo_fatal(f"Unknown build kind {other!r}")


def _clean(conf, name, build_cfg):
    """Drop generated artifacts for a single build entry.

    Args:
        conf: Resolved profile configuration.
        name: The build entry's key (used only for log output).
        build_cfg: The build entry. Recognized keys:

            * ``target`` (npm/pnpm only) — deleted under
              ``conf['distribution_folder']``; must be a plain folder
              name, anything else aborts. Also aborts if the
              distribution folder is the working directory or if the
              target is, or contains, ``conf['sources_folder']``
            * ``source`` (npm/pnpm only) — its ``node_modules`` is dropped;
              defaults to the sources folder itself
            * ``clean`` (any kind) — explicit shell command run after
              the kind-specific cleanup

    Aborts on unknown ``kind``.
    """
    utils.echo_info(f"""- cleaning {build_cfg["kind"]} {name}""")

    match build_cfg["kind"]:
        # for npm and pnpm, drop the target folder and node_modules
        case "npm" | "pnpm":
            if target_dir := build_cfg.get("target"):
                if not utils.is_plain_folder_name(target_dir):
                    utils.echo_fatal(f"builds.{name}.target must be a plain folder name, got {target_dir!r}")
                # A plain name below the project directory itself could be any project folder.
                if Path(conf["distribution_folder"]).resolve() == Path.cwd().resolve():
                    utils.echo_fatal(f"distribution_folder must not be the project directory, won't drop {name}")
                target_dir = os.path.join(conf["distribution_folder"], target_dir)
                sources_dir = Path(conf["sources_folder"]).resolve()
                if Path(target_dir).resolve() in (sources_dir, *sources_dir.parents):
                    utils.echo_fatal(f"builds.{name}.target holds the sources folder, won't remove {target_dir!r}")
                utils.echo_info(f"  - dropping {target_dir}")
                utils.rmdir(target_dir)

            # todo: Later, call "npm run clean" / "pnpm run clean" or a similar command when it exists
            node_modules = os.path.join(conf["sources_folder"], build_cfg.get("source") or "", "node_modules")
            utils.echo_info(f"  - dropping {node_modules}")
            utils.rmdir(node_modules)

        case "exec":
            pass

        case other:
            utils.echo_fatal(f"Unknown build kind {other!r}")

    # Always execute explicit "clean" command if provided
    if clean_cmd := build_cfg.get("clean"):
        utils.echo_info(f"  - executing {clean_cmd=}")
        utils.system(clean_cmd)


@cli.group()
def build():
    """Build deploy artifacts (npm and pnpm bundles, exec build steps) for a ViUR project."""


@build.command(context_settings={"ignore_unknown_options": True})
@click.argument("profile", default="default")
@click.argument("additional_args", nargs=-1)
def release(profile, additional_args):
    """Build every entry in the profile's `builds` section, in declaration order."""
    conf = config.get_profile(profile)
    utils.echo_info("building started...")

    for build_name, build_cfg in conf.get("builds", {}).items():
        _build(conf, build_name, build_cfg, additional_args)

    utils.echo_info("building finished!")


@build.command(context_settings={"ignore_unknown_options": True})
@click.argument("appname")
@click.argument("additional_args", nargs=-1)
@click.argument("profile", default="default")
def app(appname, profile, additional_args):
    """Build a single application from the profile's `builds` section."""

    conf = config.get_profile(profile)

    builds = conf.get("builds", {})
    if not (build_cfg := builds.get(appname)):
        utils.echo_fatal(f"""{appname=} must be one of these options: {", ".join(builds.keys())}""")

    utils.echo_info("building started...")
    _build(conf, appname, build_cfg, additional_args)
    utils.echo_info("building finished!")


@build.command
@click.argument("target", default="")
@click.argument("profile", default="default")
def clean(target, profile):
    """Drop build artifacts for one application (TARGET) or for all builds in the profile."""

    conf = config.get_profile(profile)

    builds = conf.get("builds", {})
    if target:
        if not (build_cfg := builds.get(target)):
            utils.echo_fatal(f"""{target=} must be one of these options: {", ".join(builds.keys())}""")

        builds = {target: build_cfg}

    utils.echo_info("clean started...")

    for build_name, build_cfg in builds.items():
        _clean(conf, build_name, build_cfg)

    utils.echo_info("clean finished!")
