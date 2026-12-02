"""Tests for the guards around `viur build clean`.

Everything here deletes directories for real, so every test runs in a throwaway project below
``tmp_path`` and never in the repository.

Run: uv run --with pytest pytest tests
"""

import importlib
import os
import types
from pathlib import Path

import pytest


@pytest.fixture
def mods(tmp_path, monkeypatch):
    # viur_cli.conf writes config files into the cwd on import - keep them out of the repo.
    monkeypatch.chdir(tmp_path)
    return types.SimpleNamespace(
        build=importlib.import_module("viur_cli.build"),
        utils=importlib.import_module("viur_cli.utils"),
    )


@pytest.fixture
def project(mods, tmp_path, monkeypatch):
    """A fake project root as cwd, with a sibling ``outside`` folder that must survive everything."""
    root = tmp_path / "project"
    for folder in ("deploy/vi", "sources/fe/node_modules/pkg", "sources/node_modules/pkg"):
        (root / folder).mkdir(parents=True)
    (root / "project.json").write_text("{}")
    (tmp_path / "outside" / "sub").mkdir(parents=True)
    (tmp_path / "outside" / "sub" / "keep").write_text("keep")

    monkeypatch.chdir(root)
    # rmdir works relative to the cwd; never let it loose anywhere but below tmp_path.
    assert Path.cwd().resolve() == root.resolve()
    return root


@pytest.fixture
def tool_log(tmp_path, monkeypatch):
    """Fake ``npm`` and ``pnpm`` on the PATH that only log the folder they run in; ``$HOME`` is a throwaway."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "tool.log"
    for tool in ("npm", "pnpm"):
        script = bin_dir / tool
        script.write_text(f"#!/bin/sh\npwd -P >> '{log}'\n")
        script.chmod(0o755)
    (tmp_path / "home").mkdir()

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return log


def _profile(builds=None):
    return {"sources_folder": "./sources", "distribution_folder": "./deploy", "builds": builds or {}}


def _assert_untouched(project):
    assert (project / "project.json").is_file()
    assert (project / "deploy" / "vi").is_dir()
    assert (project / "sources" / "fe" / "node_modules" / "pkg").is_dir()
    assert (project.parent / "outside" / "sub" / "keep").is_file()


@pytest.mark.parametrize("path", [".", "", "deploy/..", "./deploy/../", "sources/fe/../.."])
def test_rmdir_refuses_cwd(mods, project, path):
    with pytest.raises(SystemExit):
        mods.utils.rmdir(path)

    _assert_untouched(project)


def test_rmdir_refuses_absolute_cwd(mods, project):
    with pytest.raises(SystemExit):
        mods.utils.rmdir(str(project))

    _assert_untouched(project)


@pytest.mark.parametrize("path", ["..", "../outside", "../outside/sub", "deploy/../../outside/sub"])
def test_rmdir_refuses_path_outside_cwd(mods, project, path):
    with pytest.raises(SystemExit):
        mods.utils.rmdir(path)

    _assert_untouched(project)


def test_rmdir_refuses_absolute_path_outside_cwd(mods, project):
    with pytest.raises(SystemExit):
        mods.utils.rmdir(str(project.parent / "outside" / "sub"))

    _assert_untouched(project)


@pytest.mark.parametrize("path", ["deploy/link", "deploy/link/sub"])
def test_rmdir_refuses_symlink_leaving_cwd(mods, project, path):
    (project / "deploy" / "link").symlink_to(project.parent / "outside", target_is_directory=True)

    with pytest.raises(SystemExit):
        mods.utils.rmdir(path)

    _assert_untouched(project)


def test_rmdir_refuses_symlink_to_cwd(mods, project):
    (project / "deploy" / "self").symlink_to(project, target_is_directory=True)

    with pytest.raises(SystemExit):
        mods.utils.rmdir("deploy/self")

    _assert_untouched(project)


def test_rmdir_removes_folder_below_cwd(mods, project):
    mods.utils.rmdir("deploy/vi")
    mods.utils.rmdir("./sources/fe/../fe/node_modules")
    mods.utils.rmdir("deploy/missing")

    assert not (project / "deploy" / "vi").exists()
    assert not (project / "sources" / "fe" / "node_modules").exists()
    assert (project / "deploy").is_dir()
    assert (project / "sources" / "fe").is_dir()
    assert (project / "project.json").is_file()


@pytest.mark.parametrize("kind", ["npm", "pnpm"])
@pytest.mark.parametrize("target", [".", "..", "../sources", "vi/..", "vi/sub", "vi/", "/vi", ["vi"]])
def test_clean_refuses_target_that_is_no_plain_name(mods, project, capsys, kind, target):
    with pytest.raises(SystemExit):
        mods.build._clean(_profile(), "fe", {"kind": kind, "source": "fe", "target": target})

    assert "builds.fe.target must be a plain folder name" in capsys.readouterr().out
    _assert_untouched(project)


def test_clean_refuses_absolute_target_outside_cwd(mods, project, capsys):
    target = str(project.parent / "outside" / "sub")

    with pytest.raises(SystemExit):
        mods.build._clean(_profile(), "fe", {"kind": "npm", "source": "fe", "target": target})

    assert "builds.fe.target must be a plain folder name" in capsys.readouterr().out
    _assert_untouched(project)


@pytest.mark.parametrize("kind", ["npm", "pnpm"])
def test_clean_drops_plain_target_and_node_modules(mods, project, kind):
    mods.build._clean(_profile(), "fe", {"kind": kind, "source": "fe", "target": "vi"})

    assert not (project / "deploy" / "vi").exists()
    assert not (project / "sources" / "fe" / "node_modules").exists()
    assert (project / "deploy").is_dir()
    assert (project / "sources" / "fe").is_dir()
    assert (project / "sources" / "node_modules" / "pkg").is_dir()


@pytest.mark.parametrize(
    ("name", "plain"),
    [
        ("vi", True),
        ("my-admin_2", True),
        ("", False),
        (".", False),
        ("..", False),
        ("a/b", False),
        ("a/", False),
        ("/a", False),
        ("../a", False),
        (None, False),
        (["a"], False),
    ],
)
def test_is_plain_folder_name(mods, name, plain):
    assert mods.utils.is_plain_folder_name(name) is plain


@pytest.mark.parametrize("kind", ["npm", "pnpm"])
@pytest.mark.parametrize("build_cfg", [{}, {"source": None}, {"source": ""}])
def test_build_without_source_runs_in_sources_folder(mods, monkeypatch, kind, build_cfg):
    cmds = []
    monkeypatch.setattr(mods.utils, "system", cmds.append)

    mods.build._build(_profile(), "fe", {"kind": kind, "command": "build", **build_cfg}, ())

    assert cmds == [f"cd ./sources/ && {kind} install && {kind} run build"]


@pytest.mark.parametrize("kind", ["npm", "pnpm"])
@pytest.mark.parametrize("build_cfg", [{}, {"source": None}, {"source": ""}])
def test_clean_without_source_drops_only_workspace_node_modules(mods, project, kind, build_cfg):
    mods.build._clean(_profile(), "fe", {"kind": kind, **build_cfg})

    assert not (project / "sources" / "node_modules").exists()
    assert (project / "sources").is_dir()
    _assert_untouched(project)


@pytest.mark.parametrize("sources_folder", [".", "./", ""])
def test_clean_without_source_keeps_project_when_sources_folder_is_cwd(mods, project, sources_folder):
    (project / "node_modules" / "pkg").mkdir(parents=True)
    conf = {**_profile(), "sources_folder": sources_folder}

    mods.build._clean(conf, "fe", {"kind": "npm"})

    assert not (project / "node_modules").exists()
    assert (project / "sources" / "node_modules" / "pkg").is_dir()
    _assert_untouched(project)


@pytest.mark.parametrize("source", ["../..", "../../outside/sub", "fe/../../.."])
def test_clean_refuses_source_leaving_cwd(mods, project, source):
    (project.parent / "node_modules" / "pkg").mkdir(parents=True)
    (project.parent / "outside" / "sub" / "node_modules" / "pkg").mkdir(parents=True)

    with pytest.raises(SystemExit):
        mods.build._clean(_profile(), "fe", {"kind": "npm", "source": source})

    assert (project.parent / "node_modules" / "pkg").is_dir()
    assert (project.parent / "outside" / "sub" / "node_modules" / "pkg").is_dir()
    _assert_untouched(project)


@pytest.mark.parametrize("kind", ["npm", "pnpm"])
@pytest.mark.parametrize("build_cfg", [{}, {"source": None}, {"source": ""}])
def test_build_with_empty_sources_folder_runs_in_project(mods, project, tool_log, kind, build_cfg):
    conf = {**_profile(), "sources_folder": ""}

    mods.build._build(conf, "fe", {"kind": kind, "command": "build", **build_cfg}, ())

    # once for "install", once for "run build"
    assert tool_log.read_text().splitlines() == [str(project.resolve())] * 2


@pytest.mark.parametrize("kind", ["npm", "pnpm"])
def test_build_changes_into_source_with_spaces(mods, project, tool_log, kind):
    (project / "sources" / "my app").mkdir()

    mods.build._build(_profile(), "fe", {"kind": kind, "source": "my app", "command": "build"}, ())

    assert tool_log.read_text().splitlines() == [str((project / "sources" / "my app").resolve())] * 2


@pytest.mark.parametrize(
    "source",
    [
        "fe; touch INJECTED #",
        "fe && touch INJECTED #",
        "fe | touch INJECTED #",
        "$(touch INJECTED)",
        "`touch INJECTED`",
        "fe'; touch INJECTED #",
        'fe"; touch INJECTED #',
        "fe\ntouch INJECTED #",
    ],
)
def test_build_does_not_run_shell_code_from_source(mods, project, tool_log, source):
    # No such folder exists, so the "cd" fails and the build aborts.
    with pytest.raises(SystemExit):
        mods.build._build(_profile(), "fe", {"kind": "npm", "source": source, "command": "build"}, ())

    assert not list(project.parent.rglob("INJECTED"))
    assert not tool_log.exists()
    _assert_untouched(project)


@pytest.mark.parametrize("distribution_folder", [".", "./", "", "deploy/..", "ABSOLUTE", "LINK"])
@pytest.mark.parametrize("target", ["sources", "deploy", "missing"])
def test_clean_refuses_distribution_folder_that_is_cwd(mods, project, capsys, distribution_folder, target):
    if distribution_folder == "ABSOLUTE":
        distribution_folder = str(project)
    elif distribution_folder == "LINK":
        (project / "dist").symlink_to(project, target_is_directory=True)
        distribution_folder = "dist"
    conf = {**_profile(), "distribution_folder": distribution_folder}

    with pytest.raises(SystemExit):
        mods.build._clean(conf, "fe", {"kind": "npm", "source": "fe", "target": target})

    assert "distribution_folder must not be the project directory" in capsys.readouterr().out
    _assert_untouched(project)


@pytest.mark.parametrize(
    ("distribution_folder", "sources_folder"),
    [
        ("./pkg", "./pkg/vi"),  # target is the sources folder
        ("pkg", "pkg/vi/"),
        ("./pkg", "./pkg/vi/src"),  # target contains the sources folder
        ("./pkg", "./pkg/other/../vi/src"),
        ("./pkg", "LINK"),  # sources folder reached through a symlink
    ],
)
def test_clean_refuses_target_holding_the_sources_folder(mods, project, capsys, distribution_folder, sources_folder):
    (project / "pkg" / "vi" / "src" / "fe" / "node_modules").mkdir(parents=True)
    (project / "pkg" / "vi" / "src" / "main.js").write_text("code")
    (project / "pkg" / "other").mkdir()
    if sources_folder == "LINK":
        (project / "src").symlink_to(project / "pkg" / "vi" / "src", target_is_directory=True)
        sources_folder = "./src"
    conf = {**_profile(), "distribution_folder": distribution_folder, "sources_folder": sources_folder}

    with pytest.raises(SystemExit):
        mods.build._clean(conf, "fe", {"kind": "npm", "source": "fe", "target": "vi"})

    assert "builds.fe.target" in capsys.readouterr().out
    assert (project / "pkg" / "vi" / "src" / "main.js").is_file()
    assert (project / "pkg" / "vi" / "src" / "fe" / "node_modules").is_dir()
    _assert_untouched(project)


@pytest.mark.parametrize("distribution_folder", ["./deploy", "deploy", "deploy/", "ABSOLUTE"])
@pytest.mark.parametrize("sources_folder", ["./sources", "sources", ".", ""])
def test_clean_accepts_regular_folders(mods, project, distribution_folder, sources_folder):
    if distribution_folder == "ABSOLUTE":
        distribution_folder = str(project / "deploy")
    (project / "fe" / "node_modules").mkdir(parents=True)
    conf = {**_profile(), "distribution_folder": distribution_folder, "sources_folder": sources_folder}

    mods.build._clean(conf, "fe", {"kind": "npm", "source": "fe", "target": "vi"})

    assert not (project / "deploy" / "vi").exists()
    assert not (project / (sources_folder or ".") / "fe" / "node_modules").exists()
    assert (project / "deploy").is_dir()
    assert (project / "sources" / "fe").is_dir()
    assert (project / "project.json").is_file()


def _invoke(mods, monkeypatch, command, args, profile):
    """Run a ``viur build`` subcommand against a fake config holding ``profile`` as every profile."""
    from click.testing import CliRunner

    # config is None outside a viur project, so replace the whole object.
    monkeypatch.setattr(mods.build, "config", types.SimpleNamespace(get_profile=lambda name: profile))
    return CliRunner().invoke(command, args)


NO_BUILDS = {"sources_folder": "./sources", "distribution_folder": "./deploy"}


@pytest.mark.parametrize("profile", [NO_BUILDS, {**NO_BUILDS, "builds": {}}, _profile({"vi": {"kind": "exec"}})])
@pytest.mark.parametrize("command", ["app", "clean"])
def test_unknown_build_ends_with_not_found_error(mods, project, monkeypatch, command, profile):
    result = _invoke(mods, monkeypatch, getattr(mods.build, command), ["nope"], profile)

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert "'nope' must be one of these options" in result.output
    _assert_untouched(project)


def test_clean_all_without_builds_does_nothing(mods, project, monkeypatch):
    result = _invoke(mods, monkeypatch, mods.build.clean, [], NO_BUILDS)

    assert result.exit_code == 0, repr(result.exception)
    _assert_untouched(project)


@pytest.mark.parametrize("link_target", ["ABSOLUTE", "vi", "../deploy/vi", "gone"])
@pytest.mark.parametrize("path", ["deploy/alias", "deploy/alias/", "./deploy/../deploy/alias"])
def test_rmdir_removes_symlink_but_not_its_target(mods, project, link_target, path):
    (project / "deploy" / "vi" / "keep").write_text("keep")
    link = project / "deploy" / "alias"
    link.symlink_to(project / "deploy" / "vi" if link_target == "ABSOLUTE" else link_target)

    mods.utils.rmdir(path)

    assert not link.is_symlink()
    assert (project / "deploy" / "vi" / "keep").is_file()
    _assert_untouched(project)


def test_clean_removes_symlinked_target_but_not_the_folder_behind_it(mods, project):
    (project / "deploy" / "vi" / "keep").write_text("keep")
    (project / "deploy" / "alias").symlink_to("vi")

    mods.build._clean(_profile(), "fe", {"kind": "npm", "source": "fe", "target": "alias"})

    assert not (project / "deploy" / "alias").is_symlink()
    assert (project / "deploy" / "vi" / "keep").is_file()
    assert not (project / "sources" / "fe" / "node_modules").exists()
