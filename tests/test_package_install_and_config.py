"""Tests for the frontend package installers and the config loader.

Run: uv run --with pytest pytest tests
"""

import importlib
import types
import urllib.request

import pytest
import requests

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


class FakeConfig(dict):
    """Stand-in for ``ProjectConfig`` that counts ``save()`` calls instead of writing a file."""

    def __init__(self, builds=None):
        super().__init__(default={"distribution_folder": "deploy", "builds": builds or {}})
        self.saves = 0

    def save(self):
        self.saves += 1

    def get_profile(self, profile):
        return self["default"]


def _use_config(monkeypatch, package, builds=None):
    # config is None outside a viur project, so replace the whole object.
    config = FakeConfig(builds)
    monkeypatch.setattr(package, "config", config)
    return config


def _fake_release(monkeypatch, package, name):
    """Let the GitHub releases API answer every request with a release called ``name``."""
    response = types.SimpleNamespace(ok=True, json=lambda: {"name": name})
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
