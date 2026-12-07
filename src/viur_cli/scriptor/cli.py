import datetime
import click
import requests
import os
import difflib
import asyncio
import sys
import glob
from requests.sessions import cookiejar_from_dict
from viur.scriptor import Modules
from ..cli import cli
from ..conf import scriptor_config
from .login import ensure_login

# Global modules instance that will be initialized when needed
_modules = None


def get_modules():
    """Get or create the global Modules instance"""
    global _modules
    if _modules is None:
        _modules = Modules(scriptor_config["base_url"], cookies=scriptor_config["cookies"])
        asyncio.run(_modules.init())

    return _modules


def normalize_path(path: str | None) -> str:
    """
    Normalize a tree path for comparison.

    The server stores node and leaf paths without surrounding slashes, whereas paths
    derived from the local working directory may carry a leading or trailing slash.

    :param path: The path to normalize, may be ``None``.
    :return: The path without leading or trailing slashes.
    """
    return (path or "").strip("/")


def scripts_differ(remote: str | None, local: str | None) -> bool:
    """
    Compare a remote and a local script, ignoring differing line endings.

    Scripts edited in the browser are stored with CRLF, whereas local files usually use
    LF. Comparing them line by line -- as ``pull`` already does -- keeps both commands
    from reporting a file as modified just because of its line endings.

    :param remote: The script as stored on the server, may be ``None``.
    :param local: The script as read from the working directory, may be ``None``.
    :return: True if the scripts differ in anything but their line endings.
    """
    return (remote or "").splitlines() != (local or "").splitlines()


@cli.group()
def script():
    """Pull, push, and run ViUR Scriptor scripts against a deployed app."""


@script.command()
@click.option("--url", default=None, help="Set the server url")
@click.option("--username", default=None, help="Set the username")
@click.option("--working_dir", default=None, help="Set the working directory where scripts are stored to")
def configure(url: str, username: str, working_dir: str):
    """Update Scriptor connection settings (base URL, username, working dir).

    Only flags that are passed are written; the rest of the
    `viur_scriptor_config.json` keeps its previous values.
    """
    if not any([url, username, working_dir]):
        click.echo("No parameters provided. Use one or more of the following options:")
        click.echo("  --url         Set the server URL")
        click.echo("  --username    Set the username")
        click.echo("  --working_dir Set the working directory where scripts are stored to")
        return

    changed = []

    if url:
        scriptor_config["base_url"] = url
        changed.append(f"url = {url}")

    if username:
        scriptor_config["username"] = username
        changed.append(f"username = {username}")

    if working_dir:
        scriptor_config["working_dir"] = working_dir.replace("\\", "/")
        changed.append(f"working_dir = {working_dir}")

    click.echo("Configuration updated:")
    for entry in changed:
        click.echo(f"  {entry}")

    scriptor_config.save()


@script.command()
def setup():
    """Authenticate against the configured Scriptor base URL and persist the session.

    Starts a login through the browser first (requires viur-core
    >= 3.8.21) and waits for its callback. Ctrl+C, or a callback server
    that cannot be started, leads to a username and password prompt
    instead. The resulting cookies are stored in
    `viur_scriptor_config.json` for subsequent `viur script pull/push/run`.
    """

    base_url = scriptor_config.get("base_url")

    try:
        click.echo("This Feature is only available on viur-core 3.8.21 or higher.")
        res = ensure_login("", host=base_url)
        if res:
            return
    except KeyboardInterrupt:
        pass
    try:
        session = requests.session()
        skey = session.get(base_url + "/json/skey")
        username: str = scriptor_config.get("username", "")
        if not username:
            username = click.prompt("Enter the username")

        password: str = click.prompt("Enter the password", hide_input=True)

        response = session.post(
            base_url + "/json/user/auth_userpassword/login",
            data={"skey": skey.json(), "name": username, "password": password},
        )

        if response.json() != "FAILURE":
            scriptor_config["cookies"] = session.cookies.get_dict()
            scriptor_config.save()
            click.echo("Setup done")
        else:
            scriptor_config["cookies"] = {}
            click.echo("Failed to login. Did you maybe entered the wrong password?")
    except KeyboardInterrupt:
        pass


def check_session(ctx: click.Context):
    base_url = scriptor_config.get("base_url")

    s = requests.Session()
    s.cookies = cookiejar_from_dict(scriptor_config["cookies"])

    response = s.get(base_url + "/vi/user/view/self", cookies=scriptor_config["cookies"])
    if not response.ok:
        click.echo("Invalid session, please run `viur script setup` again. okay ?")
        ctx.invoke(setup)
        ctx.close()
    # init modules
    get_modules()


@script.command()
@click.option("--force", default=False, is_flag=True, help="Overwrite local files without asking for confirmation")
@click.pass_context
def pull(ctx: click.Context, force: bool):
    """Download all server-side Scriptor scripts into the local working_dir.

    Existing files with diverging content prompt for confirmation
    before being overwritten, unless ``--force`` is set.
    """
    check_session(ctx)

    async def main():
        # In the new API, we don't need to call structure
        modules = get_modules()
        tree = await modules.get_module("script")
        working_dir = scriptor_config.get("working_dir")

        stats = {"new": 0, "updated": 0, "skipped": 0, "unchanged": 0, "dirs": 0}

        async def process_entry(entry: dict, is_node: bool):
            _path = os.path.join(working_dir, entry["path"].lstrip("/"))

            if is_node:
                if not os.path.exists(_path):
                    click.echo(click.style(f"  mkdir {entry['path']}", fg="blue"))
                    os.makedirs(_path)
                    stats["dirs"] += 1
            else:
                click.echo(f"  check {entry['path']}", nl=False)

                def create_file():
                    with open(_path, "a+") as f:
                        f.write(entry["script"] or "")

                if os.path.exists(_path):
                    if force:
                        with open(_path, "r") as f:
                            changed = scripts_differ(entry["script"], f.read())
                        os.remove(_path)
                        create_file()
                        if changed:
                            click.echo(click.style("  [updated]", fg="yellow"))
                            stats["updated"] += 1
                        else:
                            click.echo(click.style("  [ok]", fg="green"))
                            stats["unchanged"] += 1
                    else:
                        with open(_path, "r") as f:
                            local_content = f.read()
                        remote_content = entry["script"] or ""
                        diff = list(
                            difflib.unified_diff(
                                remote_content.splitlines(),
                                local_content.splitlines(),
                                fromfile=f"server/{entry['path'].lstrip('/')}",
                                tofile=f"local/{entry['path'].lstrip('/')}",
                                lineterm="",
                            )
                        )
                        if diff:
                            click.echo(click.style("  [diff]", fg="yellow"))
                            for line in diff:
                                if line.startswith("+++") or line.startswith("---"):
                                    click.echo(click.style(line, bold=True))
                                elif line.startswith("@@"):
                                    click.echo(click.style(line, fg="cyan"))
                                elif line.startswith("+"):
                                    click.echo(click.style(line, fg="green"))
                                elif line.startswith("-"):
                                    click.echo(click.style(line, fg="red"))
                                else:
                                    click.echo(line)
                            if click.confirm(f"Overwrite local {entry['path']} with remote version?"):
                                os.remove(_path)
                                create_file()
                                stats["updated"] += 1
                            else:
                                stats["skipped"] += 1
                        else:
                            click.echo(click.style("  [ok]", fg="green"))
                            stats["unchanged"] += 1
                else:
                    click.echo(click.style("  [new]", fg="green"))
                    create_file()
                    stats["new"] += 1

        click.echo("Fetching scripts from server...")

        # Process nodes first
        async for node in tree.list(skel_type="node"):
            await process_entry(node, True)

        # Then process leaves
        async for leaf in tree.list(skel_type="leaf"):
            await process_entry(leaf, False)

        click.echo("")
        click.echo(click.style("Summary:", bold=True))
        click.echo(f"  new:       {stats['new']}")
        click.echo(f"  updated:   {stats['updated']}")
        click.echo(f"  skipped:   {stats['skipped']}")
        click.echo(f"  unchanged: {stats['unchanged']}")

    asyncio.run(main())


@script.command()
@click.option(
    "--force",
    "-f",
    is_flag=True,
    default=False,
    help="Overwrite changed and create missing scripts on the server without asking",
)
@click.option(
    "--watch",
    "-w",
    is_flag=True,
    default=False,
    help="Stay running and push every .py file of the script folder when it changes",
)
@click.pass_context
def push(ctx: click.Context, force: bool, watch: bool):
    """Upload local working_dir scripts to the server.

    Files whose content equals the server-side copy (line endings
    ignored) are skipped. Changed and new files are pushed after a
    confirmation, or without asking with ``--force``. With ``--watch``
    nothing is pushed up front: the command stays running and pushes
    every ``.py`` file when it is modified.
    """

    check_session(ctx)

    async def main(file_path: str = None):
        modules = get_modules()
        tree = await modules.get_module("script")

        # In the new API, we don't need to call structure
        working_dir = scriptor_config.get("working_dir")
        _files = glob.glob(f"{working_dir}/**/*", recursive=True)
        for file in _files:
            _real_file = file
            if file_path and file_path != _real_file:
                # only push a single file
                continue
            parent = os.path.dirname(file)
            _type = "leaf"
            if os.path.isdir(file):
                _type = "node"

            tmp = working_dir
            if not working_dir.endswith("/"):
                tmp += "/"
            file = file.removeprefix(tmp)

            is_root = False
            parent = parent.removeprefix(tmp).removeprefix(working_dir.replace("/", ""))
            if not parent:
                is_root = True

            try:
                # Search for the entry with the given path
                entry = None
                async for item in tree.list(skel_type=_type):
                    if normalize_path(item.get("path")) == normalize_path(file):
                        entry = item
                        break

                if not entry:
                    raise StopAsyncIteration
                if _type == "leaf":
                    with open(_real_file, "r") as f:
                        file_content = f.read()

                        if scripts_differ(entry["script"], file_content):
                            can_push = force
                            if not can_push:
                                can_push = click.confirm(f"Content of {file} changed. Overwrite?")

                            if can_push:
                                date = datetime.datetime.now().strftime("%H:%M:%S")
                                click.echo(f"{date if watch else ''} Push {_real_file}")
                                await tree.edit(entry["key"], {"script": file_content}, skel_type=_type)

            except StopAsyncIteration:
                text = "folder"
                if _type == "leaf":
                    text = "file"

                can_push = force
                if not can_push:
                    can_push = click.confirm(f"There is no {text} named {file}. Create it?")

                if can_push:
                    # Get the root node
                    root_node_entry = None
                    async for node in tree.list(skel_type="node"):
                        if node.get("parententry") is None:
                            root_node_entry = node
                            break

                    if root_node_entry is None:
                        click.echo(
                            click.style(
                                "Unable to determine the root node of the script tree. "
                                "Make sure the server is reachable and the session is still valid, "
                                "otherwise run `viur script setup` again.",
                                fg="red",
                            )
                        )
                        return

                    parent_entry = root_node_entry
                    if not is_root:
                        # Find parent entry
                        parent_entry = None
                        async for node in tree.list(skel_type="node"):
                            if normalize_path(node.get("path")) == normalize_path(parent):
                                parent_entry = node
                                break

                        if parent_entry is None:
                            click.echo(
                                click.style(
                                    f"Skipping {file}, because its parent folder {parent} "
                                    "does not exist on the server.",
                                    fg="red",
                                )
                            )
                            continue

                    last = file
                    if file.count("/") > 0:
                        _split = [_f for _f in file.split("/") if _f]
                        last = _split[len(_split) - 1]

                    args = {
                        "name": last,
                        # "parentrepo": root_node_entry["key"],
                        # "parententry": parent_entry["key"],
                        "node": parent_entry["key"],
                        "path": file,
                        "plugin": False,
                    }

                    if _type != "node":
                        update_file = False
                        with open(_real_file, "r") as f:
                            args.update({"script": f.read()})

                            if not args["script"]:
                                args["script"] = "#### scriptor ####"
                                update_file = True
                        if update_file:
                            with open(_real_file, "w") as f:
                                f.truncate()
                                f.write(args["script"])

                    click.echo(f"Push {_real_file}")
                    await tree.add(args, skel_type=_type)

    if watch:
        print("Watching...")

        def watch_loop():
            from watchdog.events import RegexMatchingEventHandler
            from watchdog.observers import Observer
            import time

            modified_files = {}

            def on_modified(event):
                try:
                    if event.src_path.endswith("~"):
                        return
                    if not os.path.exists(event.src_path):
                        return
                    if event.src_path not in modified_files:
                        modified_files[event.src_path] = os.path.getmtime(event.src_path)
                    elif os.path.getmtime(event.src_path) == modified_files[event.src_path]:
                        return
                    modified_files[event.src_path] = os.path.getmtime(event.src_path)
                    asyncio.run(main(event.src_path))
                except Exception as e:
                    import traceback

                    print(f"Error: on file {event.src_path} {e}")
                    traceback.print_exc()

            regexes = [r".*\.py$"]
            ignore_regexes = []
            ignore_directories = True
            case_sensitive = False
            event_handler = RegexMatchingEventHandler(
                regexes=regexes,
                ignore_regexes=ignore_regexes,
                ignore_directories=ignore_directories,
                case_sensitive=case_sensitive,
            )
            event_handler.on_modified = on_modified

            observer = Observer()
            observer.schedule(event_handler, scriptor_config.get("working_dir"), recursive=True)
            observer.start()
            try:
                while True:
                    time.sleep(1)
            finally:
                observer.stop()
                observer.join()

        watch_loop()
        return
    asyncio.run(main())


@script.command()
@click.argument("path", required=True)
@click.argument("args", nargs=-1)
@click.pass_context
def run(ctx: click.Context, path: str, args=None):
    """Execute `working_dir/PATH` locally with the configured Scriptor session."""
    check_session(ctx)

    for dir in (os.path.dirname(os.path.realpath(__file__)), scriptor_config.get("working_dir")):
        if dir not in sys.path:
            sys.path.insert(0, dir)

    async def main():
        # The new API doesn't need explicit init
        import logging
        import importlib

        logging.getLogger().setLevel(logging.INFO)
        import viur.scriptor

        await viur.scriptor._init_modules(
            script_params=args, base_url=scriptor_config["base_url"], cookies=scriptor_config["cookies"]
        )
        # fixme: there should be a better method than this below
        module = importlib.import_module(path.replace("/", ".").removesuffix(".py"))

        await module.main()

    asyncio.run(main())
