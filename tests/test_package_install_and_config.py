"""Tests for the frontend package installers and the config loader.

Run: uv run --with pytest pytest tests
"""

import importlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import urllib.error
import zipfile
import urllib.request

import pytest
import requests
from click.testing import CliRunner

ADMIN_URL = "https://github.com/viur-framework/vi-admin/releases/download/v4.0.8/viur-vi.zip"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError(f"unexpected network access: {args!r}")

    monkeypatch.setattr(requests.sessions.Session, "request", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)


@pytest.fixture
def package(tmp_path, monkeypatch):
    # viur_cli.conf writes config files into the cwd on import - keep them out of the repo.
    monkeypatch.chdir(tmp_path)
    return importlib.import_module("viur_cli.package")


@pytest.fixture
def conf(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return importlib.import_module("viur_cli.conf")


def _write_project(conf, **content):
    """Write a ``project.json`` into the cwd that loads without a prompt or a release notes lookup."""
    content = {"format": conf.ProjectConfig.VERSION, "cli-version": conf.cli_version, "default": {}} | content
    with open("project.json", "w") as f:
        json.dump(content, f)


def _read_project():
    with open("project.json") as f:
        return json.load(f)


class FakeConfig(dict):
    """Stand-in for ``ProjectConfig`` that counts ``save()`` calls instead of writing a file."""

    def __init__(self, builds=None):
        super().__init__(default={"distribution_folder": "deploy", "builds": builds or {}})
        self.saves = 0

    def save(self):
        self.saves += 1

    def get_profile(self, profile):
        return self["default"].copy() | self.get(profile, {})


def _use_config(monkeypatch, package, builds=None):
    # config is None outside a viur project, so replace the whole object.
    config = FakeConfig(builds)
    monkeypatch.setattr(package, "config", config)
    return config


def _release(name, assets=("viur-vi.zip", "source.zip")):
    """The part of a GitHub release description the installers read."""
    return {"name": name, "assets": [{"name": asset} for asset in assets]}


def _fake_release(monkeypatch, package, name):
    """Let the GitHub releases API answer every request with a release called ``name``."""
    response = types.SimpleNamespace(ok=True, json=lambda: _release(name))
    monkeypatch.setattr(package.requests, "get", lambda url, **kwargs: response)


def test_get_version_info_saves_only_a_changed_version(package, monkeypatch):
    config = _use_config(
        monkeypatch, package, {"admin": {"kind": "exec", "command": "viur admin install", "version": "4.0.8"}}
    )
    _fake_release(monkeypatch, package, "v4.0.8")

    assert package.get_version_info("admin", "latest") == ("v4.0.8", ADMIN_URL)
    assert config.saves == 0

    _fake_release(monkeypatch, package, "v4.0.9")
    package.get_version_info("admin", "latest")

    assert config["default"]["builds"]["admin"]["version"] == "4.0.9"
    assert config.saves == 1


@pytest.mark.parametrize("version", ["", "v"])
def test_get_version_info_rejects_empty_version(package, monkeypatch, capsys, version):
    config = _use_config(monkeypatch, package)
    _fake_release(monkeypatch, package, "v4.0.8")

    with pytest.raises(SystemExit):
        package.get_version_info("admin", version)

    assert "version must not be empty" in capsys.readouterr().out
    assert config.saves == 0


@pytest.mark.parametrize("software", ["admin", "scriptor", "vi"])
@pytest.mark.parametrize(("version", "suffix"), [("latest", ""), ("4.0.8", " 4.0.8")])
def test_get_version_info_writes_current_command_form(package, monkeypatch, software, version, suffix):
    config = _use_config(monkeypatch, package)
    _fake_release(monkeypatch, package, "v4.0.8")

    package.get_version_info(software, version)

    assert config["default"]["builds"][software]["command"] == f"viur {software} install{suffix}"
    assert "install" in package.cli.commands[software].commands


def test_migrate_rewrites_deprecated_install_commands(conf):
    _write_project(
        conf,
        default={
            "vi": "v3.0.0",
            "builds": {
                "admin": {"kind": "exec", "command": "viur package install admin", "version": "4.0.8"},
                "scriptor": {"kind": "exec", "command": "viur package install scriptor 1.2.3", "version": "1.2.3"},
                "all": {"kind": "exec", "command": "viur package install all"},
                "chained": {"kind": "exec", "command": "make && viur package install admin"},
                "fe": {"kind": "npm", "source": "fe", "command": "build"},
            },
        },
        staging={"builds": {"admin": {"kind": "exec", "command": "viur package install admin 4.0.7"}}},
    )

    conf.ProjectConfig()

    project = _read_project()
    assert {name: build["command"] for name, build in project["default"]["builds"].items()} == {
        "admin": "viur admin install",
        "scriptor": "viur scriptor install 1.2.3",
        "all": "viur admin install && viur scriptor install",
        "chained": "make && viur admin install",
        "fe": "build",
        "vi": "viur vi install",
    }
    assert project["staging"]["builds"]["admin"]["command"] == "viur admin install 4.0.7"


@pytest.mark.parametrize(
    ("args", "installed", "hint"),
    [
        (["install", "admin", "4.0.8"], ("4.0.8", "admin", "default"), "viur admin install 4.0.8"),
        (["update", "admin", "latest", "staging"], ("latest", "admin", "staging"), "viur admin update"),
    ],
)
def test_deprecated_package_command_still_installs(package, monkeypatch, args, installed, hint):
    _use_config(monkeypatch, package, {"admin": {"kind": "exec", "command": "viur admin install"}})
    calls = []
    monkeypatch.setattr(
        package, "_install_admin", lambda version, target, profile: calls.append((version, target, profile))
    )

    result = CliRunner().invoke(package.package, args)

    assert package.cli.commands["package"] is package.package
    assert result.exit_code == 0, result.output
    assert calls == [installed]
    assert "will be removed in v4.0" in result.output
    assert f"Use '{hint}' instead" in result.output
    assert "v4.0" in package.package.help and "v3.2" not in package.package.help


def _record_steps(monkeypatch, package):
    """Replace the progress bar; collect the label shown for every step it iterates."""
    labels = []

    class Bar:
        def __init__(self, steps, item_show_func, **kwargs):
            self.steps, self.show = steps, item_show_func

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            for step in self.steps:
                labels.append(self.show(step))
                yield step

    monkeypatch.setattr(package.click, "progressbar", Bar)
    return labels


def _zip_bytes(*names):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, "x")
    return buffer.getvalue()


def _fake_download(monkeypatch, payload):
    """Serve ``payload`` (bytes, or an exception to raise) for every download; return the recorded calls."""
    calls = []

    class Response(io.BytesIO):
        def info(self):
            return {}

    def urlopen(url, data=None, timeout=None, **kwargs):
        calls.append({"url": url, "timeout": timeout})
        if isinstance(payload, Exception):
            raise payload
        return Response(payload)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return calls


def test_install_scriptor_labels_every_step(package, monkeypatch, capsys):
    _use_config(monkeypatch, package)
    monkeypatch.setattr(
        package, "get_version_info", lambda software, version, profile: ("v1.2.3", "https://example.invalid/")
    )
    _fake_download(monkeypatch, _zip_bytes("deploy/scriptor/index.html"))
    labels = _record_steps(monkeypatch, package)

    package._install_scriptor("latest", target="scriptor", profile="default")

    assert labels == ["downloading scriptor...", "extracting scriptor...", "clearing scriptor...", "success!"]
    assert "Installed scriptor v1.2.3" in capsys.readouterr().out


@pytest.fixture
def installer(package, monkeypatch, tmp_path):
    """Run one of the installers inside a project whose temp folder is ``tmp_path / "tmp"``."""
    _use_config(monkeypatch, package)
    monkeypatch.setattr(
        package, "get_version_info", lambda software, version, profile: ("v1.2.3", f"https://x.invalid/{software}")
    )
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    old_install = tmp_path / "deploy" / "old" / "old.js"
    old_install.parent.mkdir(parents=True)
    old_install.touch()

    def install(software):
        getattr(package, f"_install_{software}")("latest", target="old", profile="default")

    return install


def _leftovers(tmp_path):
    return [*tmp_path.rglob("*.zip"), *(tmp_path / "tmp").iterdir()]


@pytest.mark.parametrize(
    ("software", "member", "installed"),
    [
        ("admin", "index.html", "deploy/old/index.html"),
        ("vi", "main.html", "deploy/old/main.html"),
        ("scriptor", "deploy/scriptor/index.html", "deploy/scriptor/index.html"),
    ],
)
def test_install_downloads_with_timeout_and_cleans_up(installer, monkeypatch, tmp_path, software, member, installed):
    calls = _fake_download(monkeypatch, _zip_bytes(member))

    installer(software)

    assert [call["url"] for call in calls] == [f"https://x.invalid/{software}"]
    assert calls[0]["timeout"] and calls[0]["timeout"] > 0
    assert (tmp_path / installed).is_file()
    assert not (tmp_path / "deploy" / "old" / "old.js").exists()
    assert _leftovers(tmp_path) == []


@pytest.mark.parametrize("software", ["admin", "vi", "scriptor"])
def test_install_removes_download_when_extraction_fails(installer, monkeypatch, tmp_path, software):
    _fake_download(monkeypatch, b"not a zip archive")

    with pytest.raises(zipfile.BadZipFile):
        installer(software)

    assert _leftovers(tmp_path) == []


@pytest.mark.parametrize("software", ["admin", "vi", "scriptor"])
@pytest.mark.parametrize("error", [urllib.error.URLError("no route to host"), TimeoutError("timed out")])
def test_install_aborts_cleanly_when_download_fails(installer, monkeypatch, tmp_path, capsys, software, error):
    _fake_download(monkeypatch, error)

    with pytest.raises(SystemExit):
        installer(software)

    assert f"Unable to download https://x.invalid/{software}" in capsys.readouterr().out
    assert (tmp_path / "deploy" / "old" / "old.js").exists()
    assert _leftovers(tmp_path) == []


def test_config_load_closes_the_file(conf, monkeypatch):
    _write_project(conf)
    opened = []

    def tracking_open(*args, **kwargs):
        opened.append(open(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(conf, "open", tracking_open, raising=False)

    conf.ProjectConfig()

    # read by load(), read again by migrate() to compare, written because migrate() added "builds"
    assert [f.mode for f in opened] == ["r", "r", "w"]
    assert all(f.closed for f in opened)


def _import_conf_in_subprocess(cwd, *flags):
    """Import ``viur_cli.conf`` in a fresh interpreter started in ``cwd``; any network access fails."""
    dead_proxy = "http://127.0.0.1:9"
    return subprocess.run(
        [sys.executable, *flags, "-c", "import os, viur_cli.conf; print(os.getcwd())"],
        cwd=cwd,
        env=os.environ | {"HTTP_PROXY": dead_proxy, "HTTPS_PROXY": dead_proxy, "NO_PROXY": ""},
        capture_output=True,
        text=True,
        timeout=60,
    )


def _run_in_subprocess(cwd, code, *args, flags=()):
    """Run ``code`` with ``args`` in a fresh interpreter started in ``cwd``; any network access fails."""
    dead_proxy = "http://127.0.0.1:9"
    return subprocess.run(
        [sys.executable, *flags, "-c", code, *args],
        cwd=cwd,
        env=os.environ | {"HTTP_PROXY": dead_proxy, "HTTPS_PROXY": dead_proxy, "NO_PROXY": ""},
        capture_output=True,
        text=True,
        timeout=60,
    )


USE_CONFIG = "from viur_cli.conf import config; config.get_profile('default')"
USE_SCRIPTOR_CONFIG = "from viur_cli.conf import scriptor_config; scriptor_config.get('base_url')"
RUN_CLI = "import sys; from viur_cli.cli import main; sys.argv[0] = 'viur'; main()"


def test_migrate_rejects_unknown_format(conf, capsys):
    _write_project(conf, format="9.9.9")
    before = _read_project()

    with pytest.raises(SystemExit):
        conf.ProjectConfig()

    assert "Invalid format version '9.9.9'" in capsys.readouterr().out
    assert _read_project() == before


def test_migrate_rejects_unknown_format_in_optimized_mode(conf, tmp_path):
    _write_project(conf, format="9.9.9")
    before = _read_project()

    result = _run_in_subprocess(tmp_path, USE_CONFIG, flags=("-O",))

    assert result.returncode != 0
    assert "Invalid format version '9.9.9'" in result.stdout
    assert _read_project() == before


def _probe(conf):
    class Probe(conf.Config):
        FILENAME = "no-such-config.json"

    return Probe


@pytest.mark.parametrize(
    ("start", "root"),
    [("C:\\Users\\dev\\project", "C:\\"), ("\\\\server\\share\\dev\\project", "\\\\server\\share\\")],
)
def test_config_search_stops_at_a_windows_root(conf, monkeypatch, start, root):
    # No Windows at hand: the walk is replayed on Windows path semantics instead of the real cwd.
    state = {"cwd": pathlib.PureWindowsPath(start), "moves": 0}

    def chdir(path):
        assert path == ".."
        state["moves"] += 1
        assert state["moves"] < 50, "walked past the filesystem root"
        state["cwd"] = state["cwd"].parent

    monkeypatch.setattr(conf.os, "chdir", chdir)
    monkeypatch.setattr(conf.os, "getcwd", lambda: str(state["cwd"]))
    monkeypatch.setattr(conf, "Path", types.SimpleNamespace(cwd=lambda: state["cwd"]), raising=False)

    with pytest.raises(SystemExit):
        _probe(conf)()

    assert str(state["cwd"]) == root


def test_config_search_stops_at_the_real_root(conf):
    with pytest.raises(SystemExit):
        _probe(conf)()

    assert pathlib.Path.cwd() == pathlib.Path(pathlib.Path.cwd().anchor)


def test_config_search_finds_project_in_parent_folder(conf, tmp_path, monkeypatch):
    _write_project(conf)
    nested = tmp_path / "sources" / "app"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)

    config = conf.ProjectConfig()

    assert pathlib.Path.cwd() == tmp_path
    assert config.path == str(tmp_path)


def test_import_outside_a_project_keeps_the_working_directory(conf, tmp_path):
    nested = tmp_path / "sources" / "app"
    nested.mkdir(parents=True)

    result = _import_conf_in_subprocess(nested)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(nested)
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []


def _zip_with_damaged_member():
    """A readable archive whose second member fails its CRC check during extraction."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("deploy/scriptor/index.html", "x")
        archive.writestr("deploy/scriptor/damaged.js", "PAYLOAD-PAYLOAD")
    return buffer.getvalue().replace(b"PAYLOAD-PAYLOAD", b"PAYLOAD-DAMAGED", 1)


@pytest.mark.parametrize("software", ["admin", "vi", "scriptor"])
@pytest.mark.parametrize("payload", [b"not a zip archive", _zip_with_damaged_member()], ids=["no-zip", "bad-crc"])
def test_install_keeps_old_installation_when_archive_is_bad(installer, monkeypatch, tmp_path, software, payload):
    _fake_download(monkeypatch, payload)

    with pytest.raises(zipfile.BadZipFile):
        installer(software)

    assert [str(path.relative_to(tmp_path)) for path in (tmp_path / "deploy").rglob("*") if path.is_file()] == [
        os.path.join("deploy", "old", "old.js")
    ]
    assert _leftovers(tmp_path) == []


def _install_scriptor_into(package, monkeypatch, tmp_path, distribution_folder, *members):
    """Install a scriptor archive holding ``members`` into a project using ``distribution_folder``."""
    config = _use_config(monkeypatch, package)
    config["default"]["distribution_folder"] = distribution_folder
    monkeypatch.setattr(
        package, "get_version_info", lambda software, version, profile: ("v1.2.3", "https://x.invalid/")
    )
    _fake_download(monkeypatch, _zip_bytes(*members))
    package._install_scriptor("latest", target="scriptor", profile="default")


def _files_below(folder):
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())


def test_install_scriptor_honours_distribution_folder(package, monkeypatch, tmp_path):
    project = tmp_path / "project"
    (project / "dist" / "scriptor").mkdir(parents=True)
    (project / "dist" / "scriptor" / "index-old.js").touch()
    (project / "dist" / "favicon.ico").write_text("old")
    monkeypatch.chdir(project)

    _install_scriptor_into(
        package,
        monkeypatch,
        tmp_path,
        "./dist",
        "deploy/favicon.ico",
        "deploy/scriptor/index.html",
        "deploy/static/scriptor/icon.svg",
        "deploy/static/font/font.ttf",
        "README.md",
        "docs/usage.md",
    )

    # members outside the archive's deploy/ tree are not installed anywhere
    assert _files_below(project) == [
        "dist/favicon.ico",
        "dist/scriptor/index.html",
        "dist/static/font/font.ttf",
        "dist/static/scriptor/icon.svg",
    ]
    assert (project / "dist" / "favicon.ico").read_text() == "x"


@pytest.mark.parametrize(
    "members",
    [
        ("deploy/scriptor/index.html", "../evil.txt"),
        ("deploy/scriptor/index.html", "/evil.txt"),
        ("deploy/scriptor/index.html", "deploy/../../evil.txt"),
        ("deploy/scriptor/index.html", "C:\\evil.txt"),
        ("deploy/scriptor/index.html", "deploy\\..\\..\\evil.txt"),
        ("README.md",),
        ("deployment/scriptor/index.html",),
    ],
)
def test_install_scriptor_rejects_unexpected_archive(package, monkeypatch, tmp_path, capsys, members):
    project = tmp_path / "project"
    (project / "deploy" / "scriptor").mkdir(parents=True)
    (project / "deploy" / "scriptor" / "index-old.js").touch()
    monkeypatch.chdir(project)

    with pytest.raises(SystemExit):
        _install_scriptor_into(package, monkeypatch, tmp_path, "deploy", *members)

    assert "scriptor archive" in capsys.readouterr().out
    assert _files_below(tmp_path) == ["project/deploy/scriptor/index-old.js"]


BOTH = "viur admin install && viur scriptor install"


@pytest.mark.parametrize(
    ("command", "migrated"),
    [
        ("viur package install all", BOTH),
        ("viur package install all latest", BOTH),
        (
            "viur package install all latest staging",
            "viur admin install latest staging && viur scriptor install latest staging",
        ),
        # the old form ignored the version; rewriting would silently drop what the user wrote
        ("viur package install all 4.0.8", "viur package install all 4.0.8"),
        ("viur package install all 4.0.8 staging", "viur package install all 4.0.8 staging"),
        # splicing "a && b" into a longer shell command could change what it does
        ("make || viur package install all", "make || viur package install all"),
        ("viur package install all && make", "viur package install all && make"),
        ("viur package update all", "viur package update all"),
    ],
)
def test_migrate_rewrites_install_all(conf, command, migrated):
    _write_project(conf, default={"builds": {"frontends": {"kind": "exec", "command": command}}})

    conf.ProjectConfig()

    assert _read_project()["default"]["builds"]["frontends"]["command"] == migrated


def test_get_version_info_queries_github_with_timeout(package, monkeypatch):
    _use_config(monkeypatch, package)
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs.get("timeout")))
        return types.SimpleNamespace(ok=True, json=lambda: _release("v4.0.8"))

    monkeypatch.setattr(package.requests, "get", get)

    package.get_version_info("admin", "4.0.8")

    assert [url for url, _ in calls] == ["https://api.github.com/repos/viur-framework/vi-admin/releases/tags/v4.0.8"]
    assert calls[0][1] and calls[0][1] > 0


def _http_error(status_code, reason, **headers):
    return types.SimpleNamespace(
        ok=False,
        status_code=status_code,
        reason=reason,
        headers=requests.structures.CaseInsensitiveDict(headers),
        json=lambda: {"message": reason},
    )


def _not_json():
    raise ValueError("Expecting value")


FAILED_LOOKUPS = {
    "not-found": (_http_error(404, "Not Found"), "404 Not Found"),
    # a 403 that carries no rate limit signal is a refusal, not a full quota
    "forbidden": (_http_error(403, "Forbidden", **{"X-RateLimit-Remaining": "41"}), "403 Forbidden"),
    "server-error": (_http_error(500, "Internal Server Error"), "500 Internal Server Error"),
    "redirect-loop": (requests.TooManyRedirects("Exceeded 30 redirects"), "Exceeded 30 redirects"),
    "no-asset": (types.SimpleNamespace(ok=True, json=lambda: _release("v4.0.8", assets=("notes.txt",))), "viur-vi.zip"),
    "no-name": (types.SimpleNamespace(ok=True, json=lambda: _release(None)), "Unexpected answer"),
    "empty-name": (types.SimpleNamespace(ok=True, json=lambda: _release("")), "Unexpected answer"),
    "no-json": (types.SimpleNamespace(ok=True, json=_not_json), "Unexpected answer"),
}


def _fake_lookup(monkeypatch, package, answer):
    def get(url, **kwargs):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(package.requests, "get", get)


@pytest.mark.parametrize("version", ["latest", "4.0.8"])
@pytest.mark.parametrize(("answer", "reason"), FAILED_LOOKUPS.values(), ids=FAILED_LOOKUPS)
def test_get_version_info_aborts_on_failed_lookup(package, monkeypatch, capsys, version, answer, reason):
    config = _use_config(monkeypatch, package)
    _fake_lookup(monkeypatch, package, answer)

    with pytest.raises(SystemExit):
        package.get_version_info("admin", version)

    assert reason in capsys.readouterr().out
    assert config["default"]["builds"] == {}
    assert config.saves == 0


def test_install_stops_before_download_on_failed_lookup(package, monkeypatch, tmp_path, capsys):
    _use_config(monkeypatch, package)
    _fake_lookup(monkeypatch, package, _http_error(404, "Not Found"))
    downloads = _fake_download(monkeypatch, _zip_bytes("index.html"))
    (tmp_path / "deploy" / "admin").mkdir(parents=True)
    (tmp_path / "deploy" / "admin" / "old.js").touch()

    with pytest.raises(SystemExit):
        package._install_admin("latest", target="admin", profile="default")

    assert downloads == []
    assert "Installed admin" not in capsys.readouterr().out
    assert _files_below(tmp_path) == ["deploy/admin/old.js"]


ADMIN_BUILD = {"kind": "exec", "command": "viur admin install", "version": "4.0.0"}


@pytest.mark.parametrize(
    ("staging", "recorded_in"),
    [
        # a profile's own builds replace the default ones, so that is where the version has to go
        ({"builds": {"admin": dict(ADMIN_BUILD)}}, "staging"),
        ({"builds": {"fe": {"kind": "npm", "source": "fe", "command": "build"}}}, "staging"),
        # without own builds the profile uses the default ones
        ({"application_name": "staging-app"}, "default"),
    ],
)
def test_install_records_version_in_the_profile_that_builds_it(package, monkeypatch, tmp_path, staging, recorded_in):
    config = _use_config(monkeypatch, package, {"admin": dict(ADMIN_BUILD)})
    config["staging"] = staging
    _fake_release(monkeypatch, package, "v4.0.8")
    _fake_download(monkeypatch, _zip_bytes("index.html"))

    package._install_admin("4.0.8", target="admin", profile="staging")

    other = "default" if recorded_in == "staging" else "staging"
    assert config[recorded_in]["builds"]["admin"]["version"] == "4.0.8"
    assert config.get_profile("staging")["builds"]["admin"]["version"] == "4.0.8"
    assert config[other].get("builds", {}).get("admin", ADMIN_BUILD) == ADMIN_BUILD
    assert config.saves == 1


@pytest.mark.parametrize(
    ("version", "command"),
    [("latest", "viur scriptor install latest staging"), ("4.0.8", "viur scriptor install 4.0.8 staging")],
)
def test_get_version_info_writes_profile_into_new_profile_command(package, monkeypatch, version, command):
    config = _use_config(monkeypatch, package)
    config["staging"] = {"builds": {}}
    _fake_release(monkeypatch, package, "v4.0.8")

    package.get_version_info("scriptor", version, "staging")

    assert config["staging"]["builds"]["scriptor"] == {"kind": "exec", "command": command, "version": "4.0.8"}
    assert config["default"]["builds"] == {}


def test_migrate_leaves_an_up_to_date_project_file_alone(conf):
    _write_project(conf, default={"application_name": "app", "builds": {"fe": {"kind": "npm", "command": "build"}}})
    stored = pathlib.Path("project.json").read_bytes()
    saves = []
    original_save = conf.ProjectConfig.save

    class Counting(conf.ProjectConfig):
        def save(self):
            saves.append(1)
            original_save(self)

    config = Counting()

    assert config["default"]["application_name"] == "app"
    assert saves == []
    assert pathlib.Path("project.json").read_bytes() == stored


@pytest.mark.parametrize("answer", ["yes", "no", "keep"])
def test_migrate_saves_a_format_upgrade_after_the_prompt(conf, monkeypatch, answer):
    builds = {name: {"kind": "exec", "command": f"viur {name} install"} for name in ("admin", "vi")}
    _write_project(conf, format="1.1.1", default={"builds": builds})
    monkeypatch.setattr(conf.click, "prompt", lambda **kwargs: answer)

    conf.ProjectConfig()

    project = _read_project()
    assert project["format"] == "2.0.0"
    assert sorted(project["default"]["builds"]) == {"yes": ["admin"], "no": ["vi"], "keep": ["admin", "vi"]}[answer]


def test_migrate_saves_the_new_cli_version(conf, monkeypatch):
    _write_project(conf, **{"cli-version": "0.0.1"}, default={"builds": {}})
    shown = []
    monkeypatch.setattr(conf, "print_changelog_from_github", lambda user, repo, last: shown.append(last))

    conf.ProjectConfig()

    assert shown == ["0.0.1"]
    assert _read_project()["cli-version"] == conf.cli_version


@pytest.mark.parametrize("missing", ["format", "builds"])
def test_migrate_saves_keys_it_had_to_add(conf, missing):
    content = {"cli-version": conf.cli_version, "format": "2.0.0", "default": {"builds": {}}}
    content.pop(missing, None)
    content["default"].pop(missing, None)
    pathlib.Path("project.json").write_text(json.dumps(content))

    conf.ProjectConfig()

    project = _read_project()
    assert project["format"] == "2.0.0"
    assert project["default"]["builds"] == {}


def test_config_use_reports_invalid_json_in_project_file(conf, tmp_path):
    pathlib.Path("project.json").write_text('{"default": {')

    result = _run_in_subprocess(tmp_path, USE_CONFIG)

    assert result.returncode == 1
    assert "The configuration in project.json contains invalid JSON" in result.stdout
    assert "Traceback" not in result.stderr
    assert pathlib.Path("project.json").read_text() == '{"default": {'


def test_config_use_reports_invalid_json_in_scriptor_config(conf, tmp_path):
    _write_project(conf, default={"builds": {}})
    pathlib.Path("viur_scriptor_config.json").write_text("not json")

    result = _run_in_subprocess(tmp_path, USE_SCRIPTOR_CONFIG)

    assert result.returncode == 1
    assert "The configuration in viur_scriptor_config.json contains invalid JSON" in result.stdout
    # the project config itself is fine and stays usable
    assert _run_in_subprocess(tmp_path, USE_CONFIG).returncode == 0


def test_config_use_reports_unknown_format_without_traceback(conf, tmp_path):
    _write_project(conf, format="9.9.9")

    result = _run_in_subprocess(tmp_path, USE_CONFIG)

    assert result.returncode == 1
    assert "Invalid format version '9.9.9' in project.json" in result.stdout
    assert "Traceback" not in result.stderr


def test_import_inside_a_project_stays_quiet(conf, tmp_path):
    _write_project(conf, default={"builds": {}})

    result = _import_conf_in_subprocess(tmp_path)

    assert (result.returncode, result.stdout.strip(), result.stderr) == (0, str(tmp_path), "")


def test_removed_install_command_points_to_current_commands(package):
    deprecated = importlib.import_module("viur_cli.deprecated")

    result = CliRunner().invoke(deprecated.install, ["admin"])

    assert "viur package" not in result.output
    for component in ("admin", "vi", "scriptor"):
        assert f"'viur {component} install'" in result.output
        assert "install" in package.cli.commands[component].commands


UNVERIFIABLE_LOOKUPS = {
    "primary-limit": _http_error(403, "rate limit exceeded", **{"X-RateLimit-Remaining": "0"}),
    "secondary-limit-403": _http_error(403, "Forbidden", **{"Retry-After": "60", "X-RateLimit-Remaining": "41"}),
    "secondary-limit-429": _http_error(429, "Too Many Requests"),
    "unreachable": requests.ConnectionError("no route to host"),
    "timeout": requests.Timeout("read timed out"),
}
RELEASES = "https://github.com/viur-framework/vi-admin/releases"


@pytest.mark.parametrize("answer", UNVERIFIABLE_LOOKUPS.values(), ids=UNVERIFIABLE_LOOKUPS)
@pytest.mark.parametrize(
    ("version", "url"),
    [
        ("latest", f"{RELEASES}/latest/download/viur-vi.zip"),
        ("4.0.8", f"{RELEASES}/download/v4.0.8/viur-vi.zip"),
        ("v4.0.8", f"{RELEASES}/download/v4.0.8/viur-vi.zip"),
    ],
)
def test_get_version_info_falls_back_when_lookup_is_impossible(package, monkeypatch, capsys, answer, version, url):
    config = _use_config(monkeypatch, package, {"admin": dict(ADMIN_BUILD)})
    _fake_lookup(monkeypatch, package, answer)

    assert package.get_version_info("admin", version) == (None, url)

    assert "WARNING" in capsys.readouterr().out
    assert config["default"]["builds"] == {"admin": ADMIN_BUILD}
    assert config.saves == 0


@pytest.mark.parametrize(
    ("software", "member", "installed"),
    [
        ("admin", "index.html", "deploy/old/index.html"),
        ("vi", "main.html", "deploy/old/main.html"),
        ("scriptor", "deploy/scriptor/index.html", "deploy/scriptor/index.html"),
    ],
)
def test_install_without_lookup_reports_unverified_version(
    package, monkeypatch, tmp_path, capsys, software, member, installed
):
    config = _use_config(monkeypatch, package)
    _fake_lookup(monkeypatch, package, UNVERIFIABLE_LOOKUPS["primary-limit"])
    downloads = _fake_download(monkeypatch, _zip_bytes(member))

    getattr(package, f"_install_{software}")("latest", target="old", profile="default")

    assert [call["url"].rsplit("/", 3)[1:3] for call in downloads] == [["latest", "download"]]
    assert (tmp_path / installed).is_file()
    output = capsys.readouterr().out
    assert f"Installed {software}" in output and "not be verified" in output
    assert "None" not in output
    assert config["default"]["builds"] == {}
    assert config.saves == 0


@pytest.mark.parametrize("version", ["4.0.8", "v4.0.8"])
@pytest.mark.parametrize(
    ("software", "member"),
    [("admin", "index.html"), ("vi", "main.html"), ("scriptor", "deploy/scriptor/index.html")],
)
def test_install_without_lookup_stores_requested_version(package, monkeypatch, capsys, software, member, version):
    config = _use_config(monkeypatch, package)
    _fake_lookup(monkeypatch, package, UNVERIFIABLE_LOOKUPS["primary-limit"])
    _fake_download(monkeypatch, _zip_bytes(member))

    getattr(package, f"_install_{software}")(version, target="old", profile="default")

    assert config["default"]["builds"] == {
        software: {"kind": "exec", "command": f"viur {software} install 4.0.8", "version": "4.0.8"}
    }
    assert config.saves == 1
    output = capsys.readouterr().out
    assert f"Installed {software} v4.0.8" in output and "not be verified" in output


def test_install_without_lookup_replaces_stored_version(package, monkeypatch):
    config = _use_config(monkeypatch, package, {"admin": dict(ADMIN_BUILD)})
    _fake_lookup(monkeypatch, package, UNVERIFIABLE_LOOKUPS["timeout"])
    _fake_download(monkeypatch, _zip_bytes("index.html"))

    package._install_admin("9.9.9", target="old", profile="default")

    assert config["default"]["builds"] == {"admin": {**ADMIN_BUILD, "version": "9.9.9"}}
    assert config.saves == 1


@pytest.mark.parametrize("software", ["admin", "vi", "scriptor"])
@pytest.mark.parametrize(
    ("payload", "error"),
    [
        (urllib.error.HTTPError("https://x.invalid/", 404, "Not Found", None, None), SystemExit),
        (b"<html>Not Found</html>", zipfile.BadZipFile),
    ],
    ids=["download-404", "no-zip"],
)
def test_failed_fallback_download_keeps_old_installation(package, monkeypatch, tmp_path, software, payload, error):
    config = _use_config(monkeypatch, package)
    _fake_lookup(monkeypatch, package, UNVERIFIABLE_LOOKUPS["timeout"])
    _fake_download(monkeypatch, payload)
    (tmp_path / "deploy" / "old").mkdir(parents=True)
    (tmp_path / "deploy" / "old" / "old.js").touch()

    with pytest.raises(error):
        getattr(package, f"_install_{software}")("9.9.9", target="old", profile="default")

    assert _files_below(tmp_path) == ["deploy/old/old.js"]
    assert config["default"]["builds"] == {}
    assert config.saves == 0


BROKEN_PROJECT = '{"default": {'


def test_import_with_a_broken_project_file_succeeds_quietly(conf, tmp_path):
    pathlib.Path("project.json").write_text(BROKEN_PROJECT)

    result = _import_conf_in_subprocess(tmp_path)

    assert (result.returncode, result.stdout.strip(), result.stderr) == (0, str(tmp_path), "")
    assert _files_below(tmp_path) == ["project.json"]
    assert pathlib.Path("project.json").read_text() == BROKEN_PROJECT


@pytest.mark.parametrize(
    "use",
    [
        "config['default']",
        "config['staging'] = {}",
        "'default' in config",
        "config.save()",
        "list(config)",
        "bool(config)",
        "scriptor_config.get('cookies')",
    ],
)
def test_every_use_of_a_broken_config_reports_the_reason(conf, tmp_path, use):
    pathlib.Path("project.json").write_text(BROKEN_PROJECT)

    result = _run_in_subprocess(tmp_path, f"from viur_cli.conf import config, scriptor_config; {use}")

    assert result.returncode == 1
    assert "The configuration in project.json contains invalid JSON" in result.stdout
    assert "Traceback" not in result.stderr
    assert pathlib.Path("project.json").read_text() == BROKEN_PROJECT


@pytest.mark.parametrize(
    ("args", "usage"),
    [
        (["--help"], "Usage: viur [OPTIONS] COMMAND [ARGS]..."),
        (["project", "--help"], "Usage: viur project [OPTIONS]"),
        (["build", "release", "--help"], "Usage: viur build release [OPTIONS]"),
        (["admin", "install", "--help"], "Usage: viur admin install [OPTIONS]"),
        (["script", "--help"], "Usage: viur script [OPTIONS]"),
    ],
)
def test_help_works_with_a_broken_project_file(conf, tmp_path, args, usage):
    pathlib.Path("project.json").write_text(BROKEN_PROJECT)

    result = _run_in_subprocess(tmp_path, RUN_CLI, *args)

    assert result.returncode == 0, result.stdout + result.stderr
    assert usage in result.stdout
    assert "invalid JSON" not in result.stdout + result.stderr


@pytest.mark.parametrize("args", [["project", "list"], ["build", "release"], ["admin", "install"]])
def test_command_with_a_broken_project_file_reports_the_reason(conf, tmp_path, args):
    pathlib.Path("project.json").write_text(BROKEN_PROJECT)

    result = _run_in_subprocess(tmp_path, RUN_CLI, *args)

    assert result.returncode == 1
    assert "The configuration in project.json contains invalid JSON" in result.stdout
    assert "Traceback" not in result.stderr
    assert _files_below(tmp_path) == ["project.json"]
