"""Tests for the uv version check at startup and the scriptor login callback server.

Run: uv run --with pytest pytest tests
"""

import importlib
import subprocess

import pytest
from click.testing import CliRunner


@pytest.fixture
def cli_mod(tmp_path, monkeypatch):
    # viur_cli.conf writes config files into the cwd on import - keep them out of the repo.
    monkeypatch.chdir(tmp_path)
    return importlib.import_module("viur_cli.cli")


def _uv_missing(*args, **kwargs):
    raise FileNotFoundError(2, "No such file or directory", "uv")


def _uv_fails(*args, **kwargs):
    raise subprocess.CalledProcessError(2, ["uv", "self", "version"])


def _uv_prints(text):
    return lambda *args, **kwargs: text.encode()


# `viur --help` is answered by click before the group callback runs; a subcommand runs the callback first.
@pytest.mark.parametrize("args", [["--help"], ["project", "--help"]])
@pytest.mark.parametrize("check_output", [_uv_missing, _uv_fails, _uv_prints("uv (unknown version)\n")])
def test_unusable_uv_does_not_stop_the_cli(cli_mod, monkeypatch, args, check_output):
    monkeypatch.setattr(cli_mod.subprocess, "check_output", check_output)

    result = CliRunner().invoke(cli_mod.cli, args)

    assert result.exception is None
    assert result.exit_code == 0
    assert "Usage: " in result.output
    assert "WARNING" not in result.output


def test_outdated_uv_still_warns(cli_mod, monkeypatch):
    monkeypatch.setattr(cli_mod.subprocess, "check_output", _uv_prints("uv 0.0.1 (abc 2020-01-01)\n"))

    result = CliRunner().invoke(cli_mod.cli, ["project", "--help"])

    assert result.exit_code == 0
    assert "WARNING" in result.output
    assert "Your Version: 0.0.1" in result.output


def test_current_uv_does_not_warn(cli_mod, monkeypatch):
    monkeypatch.setattr(cli_mod.subprocess, "check_output", _uv_prints(f"uv {cli_mod.MINIMAL_UV}\n"))

    result = CliRunner().invoke(cli_mod.cli, ["project", "--help"])

    assert result.exit_code == 0
    assert "WARNING" not in result.output
