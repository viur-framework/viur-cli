"""Tests for the guards around `viur build clean`.

Everything here deletes directories for real, so every test runs in a throwaway project below
``tmp_path`` and never in the repository.

Run: uv run --with pytest pytest tests
"""

import importlib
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
