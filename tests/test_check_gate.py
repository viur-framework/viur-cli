"""Tests for the audit gate behind `viur check` and `viur cloud deploy app`.

Run: uv run --with pytest pytest tests
"""

import importlib
import json
import subprocess
import types
from pathlib import Path

import pytest
import requests
from click.testing import CliRunner

CLEAN_NPM_REPORT = {
    "vulnerabilities": {},
    "metadata": {
        "vulnerabilities": {"info": 0, "low": 0, "moderate": 0, "high": 0, "critical": 0, "total": 0},
        "dependencies": {"total": 5},
    },
}
PROFILES = {
    "default": {
        "sources_folder": "./sources",
        "distribution_folder": "./deploy",
        "builds": {"web": {"kind": "npm", "source": "web"}},
    },
    "live": {
        "sources_folder": "./live-sources",
        "distribution_folder": "./deploy-live",
        "builds": {
            "shop": {"kind": "npm", "source": "shop"},
            "docs": {"kind": "exec", "command": "make", "audit": "make audit"},
        },
    },
}


class FakeConfig(dict):
    """Stand-in for ``ProjectConfig`` that records which profiles were requested."""

    def __init__(self, profiles):
        super().__init__(profiles, format="2.0.0")
        self.requested = []

    def get_profile(self, profile):
        self.requested.append(profile)
        return self[profile]


@pytest.fixture
def mods(tmp_path, monkeypatch):
    # viur_cli.conf writes config files into the cwd on import - keep them out of the repo.
    monkeypatch.chdir(tmp_path)
    return types.SimpleNamespace(
        cloud=importlib.import_module("viur_cli.cloud"),
        local=importlib.import_module("viur_cli.local"),
    )


def _fake_audit(monkeypatch, local, profiles, pip_audit=None):
    """Use the given profiles; npm reports clean, shell audits exit 0.

    ``pip_audit`` replaces the pip-audit call: an exception instance is raised,
    a ``(returncode, stdout)`` tuple is returned as its result. Default is a clean report.
    """
    config = FakeConfig(profiles)
    monkeypatch.setattr(local, "config", config)
    monkeypatch.setattr(local.shutil, "which", lambda tool: True)
    calls = []

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("cwd")))
        if isinstance(cmd, str):
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[0] == "uvx":
            if isinstance(pip_audit, Exception):
                raise pip_audit
            returncode, stdout = pip_audit or (0, json.dumps({"dependencies": []}))
            return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(CLEAN_NPM_REPORT), stderr="")

    monkeypatch.setattr(local.subprocess, "run", run)
    return config, calls


def test_do_checks_audits_the_given_profile(mods, monkeypatch):
    config, calls = _fake_audit(monkeypatch, mods.local, PROFILES)

    assert mods.local.do_checks(dev=False, profile="live") is True

    assert config.requested == ["live"]
    assert (["npm", "audit", "--json"], "./live-sources/shop") in calls
    assert ("make audit", None) in calls
    assert (["npm", "audit", "--json"], "./sources/web") not in calls


def test_do_checks_defaults_to_the_default_profile(mods, monkeypatch):
    config, calls = _fake_audit(monkeypatch, mods.local, PROFILES)

    assert mods.local.do_checks(dev=False) is True

    assert config.requested == ["default"]
    assert (["npm", "audit", "--json"], "./sources/web") in calls


@pytest.mark.parametrize(("args", "profile"), [([], "default"), (["live"], "live"), (["live", "--dev"], "live")])
def test_check_command_takes_a_profile(mods, monkeypatch, args, profile):
    config, _ = _fake_audit(monkeypatch, mods.local, PROFILES)

    result = CliRunner().invoke(mods.local.check, args)

    assert result.exit_code == 0, result.output
    assert config.requested == [profile]


def test_deploy_app_checks_the_deployed_profile(mods, monkeypatch):
    seen = []
    monkeypatch.setattr(mods.cloud, "config", FakeConfig(PROFILES))
    monkeypatch.setattr(mods.local, "do_checks", lambda *args, **kwargs: seen.append((args, kwargs)) or False)
    monkeypatch.setattr(mods.cloud, "create_req", lambda *args, **kwargs: None)

    def no_subprocess(*args, **kwargs):
        raise AssertionError(f"unexpected subprocess call: {args}")

    for name in ("run", "check_output", "check_call", "call", "Popen"):
        monkeypatch.setattr(mods.cloud.subprocess, name, no_subprocess)
    monkeypatch.setattr(mods.cloud.os, "system", no_subprocess)

    # Declining the prompt ends the deploy before anything reaches gcloud.
    result = CliRunner().invoke(mods.cloud.deploy, ["app", "live"], input="n\n")

    assert result.exit_code == 0, result.output
    assert seen == [((), {"dev": False, "profile": "live"})]


NO_BUILDS = {"default": {"sources_folder": "./sources", "distribution_folder": "./deploy", "builds": {}}}
VULNERABLE_PIP_REPORT = {"dependencies": [{"name": "x", "version": "1", "vulns": [{"id": "PYSEC-1"}]}]}


@pytest.mark.parametrize(
    ("pip_audit", "passes"),
    [
        ((0, json.dumps({"dependencies": []})), True),
        ((1, json.dumps(VULNERABLE_PIP_REPORT)), False),
        (FileNotFoundError("uvx"), False),
        ((2, ""), False),
        ((0, "not json"), False),
        ((1, ""), False),
    ],
    ids=["clean", "vulnerable", "uvx-missing", "exit-2", "broken-json", "empty-output"],
)
def test_pip_audit_that_cannot_run_fails_check(mods, monkeypatch, pip_audit, passes):
    _fake_audit(monkeypatch, mods.local, NO_BUILDS, pip_audit=pip_audit)

    assert mods.local.do_checks(dev=False) is passes


def test_pip_audit_is_skipped_outside_a_project(mods, monkeypatch, capsys):
    _, calls = _fake_audit(monkeypatch, mods.local, NO_BUILDS, pip_audit=(2, ""))
    monkeypatch.setattr(mods.local, "config", None)

    assert mods.local.do_checks(dev=False) is True

    # Without a project there is no requirements file, and pip-audit would only audit itself.
    assert calls == []
    assert "npm/pnpm audit and pip-audit" in capsys.readouterr().out


@pytest.mark.parametrize(("profile", "requirements"), [("default", "deploy"), ("live", "deploy-live")])
def test_pip_audit_reads_the_deployed_requirements(mods, monkeypatch, profile, requirements):
    _, calls = _fake_audit(monkeypatch, mods.local, PROFILES)

    assert mods.local.do_checks(dev=False, profile=profile) is True

    (cmd,) = [cmd for cmd, _ in calls if cmd[0] == "uvx"]
    assert cmd[cmd.index("-r") + 1] == str(Path(requirements) / "requirements.txt")
    # Resolving through pip would build sdists and audit versions that are not the pinned ones.
    assert "--disable-pip" in cmd
    assert "--no-deps" not in cmd


def test_pip_audit_without_requirements_file_fails_check(mods, monkeypatch, capsys):
    # What pip-audit really does for a missing, empty or unhashed file: exit 1, nothing on stdout.
    _fake_audit(monkeypatch, mods.local, NO_BUILDS, pip_audit=(1, ""))

    assert mods.local.do_checks(dev=False) is False

    out = capsys.readouterr().out
    assert str(Path("deploy") / "requirements.txt") in out
    assert "viur update requirements default" in out


def test_env_lists_builds_without_version(mods, monkeypatch):
    builds = {
        "admin": {"kind": "exec", "command": "viur admin install", "version": "4.1.0"},
        "web": {"kind": "pnpm", "source": "web"},
    }
    monkeypatch.setattr(mods.local, "config", FakeConfig({"default": {"builds": builds}}))
    monkeypatch.setattr(mods.local.shutil, "which", lambda tool: None)
    monkeypatch.setattr(mods.local, "get_user_info", dict)

    result = CliRunner().invoke(mods.local.env, [])

    assert result.exit_code == 0, result.output
    assert "Error while collecting viur info" not in result.output
    assert "admin: 4.1.0" in result.output
    assert "web: -" in result.output


def test_no_builds_message_names_both_tools(mods, monkeypatch, capsys):
    _fake_audit(monkeypatch, mods.local, NO_BUILDS)

    assert mods.local.do_checks(dev=False) is True
    assert "No npm/pnpm builds found in config - skipping npm/pnpm audit" in capsys.readouterr().out


@pytest.mark.parametrize("stdout", ["[]", "null", '"ok"', "{}", '{"dependencies": null}'])
def test_pip_audit_report_without_dependency_list_fails_check(mods, monkeypatch, stdout):
    _fake_audit(monkeypatch, mods.local, NO_BUILDS, pip_audit=(0, stdout))

    assert mods.local.do_checks(dev=False) is False


def _fake_env(monkeypatch, local, user_info):
    """Run `viur env` with no tool on the PATH; ``user_info`` replaces ``get_user_info``."""
    monkeypatch.setattr(local, "config", FakeConfig({"default": {"builds": {}}}))
    monkeypatch.setattr(local.shutil, "which", lambda tool: None)
    monkeypatch.setattr(local, "get_user_info", user_info)
    return CliRunner().invoke(local.env, [])


def _raise(error):
    def user_info():
        raise error

    return user_info


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("gcloud"), subprocess.CalledProcessError(1, ["gcloud"]), requests.ConnectionError("offline")],
    ids=["no-gcloud", "no-login", "offline"],
)
def test_env_finishes_without_user_info(mods, monkeypatch, error):
    result = _fake_env(monkeypatch, mods.local, _raise(error))

    assert result.exception is None, result.exception
    assert result.exit_code == 0
    assert "Not available" in result.output


def test_env_names_every_missing_tool(mods, monkeypatch):
    result = _fake_env(monkeypatch, mods.local, dict)

    assert result.exit_code == 0, result.output
    lines = [line.strip() for line in result.output.splitlines()]
    for tool in ("git", "python3", "python", "pyenv", "npm", "node", "gcloud"):
        assert f"\U0000274c {tool}" in lines
    assert "\U0000274c" not in lines


def _fake_deploy(monkeypatch, mods, check_passes):
    """Record the calls `cloud deploy` makes to ``create_req``, ``do_checks`` and any subprocess."""
    calls = []
    live = PROFILES["live"] | {"version": "v1", "application_name": "demo"}
    monkeypatch.setattr(mods.cloud, "config", FakeConfig(PROFILES | {"live": live}))
    monkeypatch.setattr(mods.cloud, "create_req", lambda *args, **kwargs: calls.append(("create_req", args, kwargs)))
    monkeypatch.setattr(
        mods.local, "do_checks", lambda *args, **kwargs: calls.append(("do_checks", args, kwargs)) or check_passes
    )

    def gcloud(result):
        def record(*args, **kwargs):
            calls.append(("subprocess", args, kwargs))
            return result(args[0]) if callable(result) else result

        return record

    # Each entry point answers like the real one does for a command that succeeded.
    monkeypatch.setattr(mods.cloud.subprocess, "run", gcloud(lambda argv: subprocess.CompletedProcess(argv, 0, "", "")))
    monkeypatch.setattr(mods.cloud.subprocess, "check_output", gcloud(b""))
    monkeypatch.setattr(mods.cloud.subprocess, "check_call", gcloud(0))
    monkeypatch.setattr(mods.cloud.subprocess, "call", gcloud(0))
    monkeypatch.setattr(mods.cloud.os, "system", gcloud(0))

    def no_popen(*args, **kwargs):
        raise AssertionError(f"unexpected subprocess.Popen call: {args}")

    monkeypatch.setattr(mods.cloud.subprocess, "Popen", no_popen)
    return calls


CREATE_REQ = ("create_req", (False, "live"), {"confirm_value": False})
DO_CHECKS = ("do_checks", (), {"dev": False, "profile": "live"})


def test_deploy_regenerates_requirements_before_the_checks(mods, monkeypatch):
    calls = _fake_deploy(monkeypatch, mods, check_passes=False)

    # Declining the prompt ends the deploy before anything reaches gcloud.
    result = CliRunner().invoke(mods.cloud.deploy, ["app", "live"], input="n\n")

    assert result.exit_code == 0, result.output
    assert calls == [CREATE_REQ, DO_CHECKS]


def test_deploy_passes_yes_to_the_requirements_step(mods, monkeypatch):
    calls = _fake_deploy(monkeypatch, mods, check_passes=False)

    CliRunner().invoke(mods.cloud.deploy, ["app", "live", "--yes"], input="n\n")

    assert calls == [("create_req", (True, "live"), {"confirm_value": False}), DO_CHECKS]


def test_deploy_with_skip_checks_still_regenerates_requirements(mods, monkeypatch):
    calls = _fake_deploy(monkeypatch, mods, check_passes=False)

    result = CliRunner().invoke(mods.cloud.deploy, ["app", "live", "--skip_checks"])

    assert result.exception is None, result.exception
    assert [name for name, _, _ in calls] == ["create_req", "subprocess"]
    assert calls[0] == CREATE_REQ


def test_deploy_reaches_gcloud_only_after_both_steps(mods, monkeypatch):
    calls = _fake_deploy(monkeypatch, mods, check_passes=True)

    result = CliRunner().invoke(mods.cloud.deploy, ["app", "live"])

    assert result.exception is None, result.exception
    assert calls[:2] == [CREATE_REQ, DO_CHECKS]
    ((name, (argv,), _),) = calls[2:]
    assert name == "subprocess"
    assert argv[:3] == ["gcloud", "app", "deploy"]
