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
