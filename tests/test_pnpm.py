"""Tests for pnpm builds and the pnpm audit report format.

Run: uv run --with pytest pytest tests
"""

import importlib
import json
import os
import types

import pytest

NPM_REPORT = {
    "vulnerabilities": {},
    "metadata": {
        "vulnerabilities": {"info": 0, "low": 1, "moderate": 2, "high": 0, "critical": 0, "total": 3},
        "dependencies": {"total": 50},
    },
}
# pnpm: no "total"; "dependencies" counts prod deps only, "totalDependencies" all of them
PNPM_REPORT = {
    "advisories": {},
    "metadata": {
        "vulnerabilities": {"info": 0, "low": 0, "moderate": 0, "high": 1, "critical": 1},
        "dependencies": 60,
        "totalDependencies": 77,
    },
}
CLEAN_PNPM_REPORT = {
    "advisories": {},
    "metadata": {
        "vulnerabilities": {"info": 0, "low": 0, "moderate": 0, "high": 0, "critical": 0},
        "dependencies": 5,
        "totalDependencies": 5,
    },
}


@pytest.fixture
def mods(tmp_path, monkeypatch):
    # viur_cli.conf writes config files into the cwd on import - keep them out of the repo.
    monkeypatch.chdir(tmp_path)
    return types.SimpleNamespace(
        build=importlib.import_module("viur_cli.build"),
        local=importlib.import_module("viur_cli.local"),
        utils=importlib.import_module("viur_cli.utils"),
    )


def _profile(builds):
    return {"sources_folder": "./sources", "distribution_folder": "./deploy", "builds": builds}


def _fake_audit(monkeypatch, local, builds, reports, missing=(), pnpm_version="12.22.0", shell_exits=None):
    """Use the given builds; pip-audit is clean, npm/pnpm return the given reports (exit 1 on findings).

    Tools named in ``missing`` are not on the PATH; ``pnpm --version`` prints ``pnpm_version``.
    Shell commands (the ``audit`` key) exit with the code from ``shell_exits``, default 0.
    """
    # config is None outside a viur project, so replace the whole object.
    monkeypatch.setattr(local, "config", types.SimpleNamespace(get_profile=lambda p: _profile(builds)))
    monkeypatch.setattr(local.shutil, "which", lambda tool: tool not in missing)
    calls = []

    def run(cmd, **kwargs):
        if isinstance(cmd, str):
            calls.append((cmd, kwargs.get("cwd")))
            return types.SimpleNamespace(returncode=(shell_exits or {}).get(cmd, 0), stdout="", stderr="")
        if cmd[1:] == ["--version"]:
            return types.SimpleNamespace(returncode=0, stdout=f"{pnpm_version}\n", stderr="")
        calls.append((cmd, kwargs.get("cwd")))
        report = {"dependencies": []} if cmd[0] == "uvx" else reports[cmd[0]]
        found = any(v for k, v in report.get("metadata", {}).get("vulnerabilities", {}).items() if k != "total")
        return types.SimpleNamespace(returncode=int(found), stdout=json.dumps(report), stderr="")

    monkeypatch.setattr(local.subprocess, "run", run)
    return calls


def test_build_pnpm_runs_pnpm(mods, monkeypatch):
    cmds = []
    monkeypatch.setattr(mods.utils, "system", cmds.append)

    mods.build._build(_profile({}), "fe", {"kind": "pnpm", "source": "fe", "command": "build"}, ())
    mods.build._build(_profile({}), "fe", {"kind": "npm", "source": "fe", "command": "build"}, ())

    assert cmds == [
        "cd ./sources/fe && pnpm install && pnpm run build",
        "cd ./sources/fe && npm install && npm run build",
    ]


def test_clean_pnpm_drops_target_and_node_modules(mods, monkeypatch):
    removed = []
    monkeypatch.setattr(mods.utils, "rmdir", removed.append)

    mods.build._clean(_profile({}), "fe", {"kind": "pnpm", "source": "fe", "target": "fe"})

    assert removed == [os.path.join("./deploy", "fe"), os.path.join("./sources", "fe", "node_modules")]


def test_audit_reads_npm_and_pnpm_reports(mods, monkeypatch, capsys):
    calls = _fake_audit(
        monkeypatch,
        mods.local,
        {
            "a": {"kind": "npm", "source": "a"},
            "b": {"kind": "pnpm", "source": "b"},
            "c": {"kind": "exec", "command": "true"},
        },
        {"npm": NPM_REPORT, "pnpm": PNPM_REPORT},
    )

    assert mods.local.do_checks(dev=False) is False

    assert (["npm", "audit", "--json"], "./sources/a") in calls
    assert (["pnpm", "audit", "--json"], "./sources/b") in calls
    out = capsys.readouterr().out
    assert "Total Dependencies:     50" in out  # npm
    assert "Total Dependencies:     77" in out  # pnpm totalDependencies
    assert "Total Vulnerabilities:  3" in out
    assert "Total Vulnerabilities:  2" in out


def test_audit_clean_pnpm_passes(mods, monkeypatch):
    _fake_audit(monkeypatch, mods.local, {"b": {"kind": "pnpm", "source": "b"}}, {"pnpm": CLEAN_PNPM_REPORT})

    assert mods.local.do_checks(dev=False) is True


PNPM_BUILD = {"b": {"kind": "pnpm", "source": "b"}}
# what `npm audit --json` prints without a lockfile; no "metadata" at all
ERROR_REPORT = {"error": {"code": "ENOLOCK", "summary": "This command requires an existing lockfile."}}


def test_audit_failed_report_fails_check(mods, monkeypatch):
    _fake_audit(monkeypatch, mods.local, PNPM_BUILD, {"pnpm": ERROR_REPORT})

    assert mods.local.do_checks(dev=False) is False


def test_audit_unparsable_output_fails_check(mods, monkeypatch):
    _fake_audit(monkeypatch, mods.local, PNPM_BUILD, {"pnpm": CLEAN_PNPM_REPORT})
    run = mods.local.subprocess.run

    def broken(cmd, **kwargs):
        result = run(cmd, **kwargs)
        if cmd[1:] == ["audit", "--json"]:
            result.stdout = "ERR_PNPM_AUDIT_NO_LOCKFILE"
        return result

    monkeypatch.setattr(mods.local.subprocess, "run", broken)

    assert mods.local.do_checks(dev=False) is False


def test_audit_missing_tool_fails_check(mods, monkeypatch):
    calls = _fake_audit(monkeypatch, mods.local, PNPM_BUILD, {"pnpm": CLEAN_PNPM_REPORT}, missing=("pnpm",))

    assert mods.local.do_checks(dev=False) is False
    assert not [cmd for cmd, _ in calls if cmd[0] == "pnpm"]


@pytest.mark.parametrize(
    ("version", "passes"),
    [
        ("10.99.0", False),
        ("11.28.12", False),
        ("11.28.13", True),
        ("11.40.0", True),
        ("12.0.0", False),
        ("12.21.9", False),
        ("12.22.0", True),
        ("13.0.0", True),
        ("garbage", False),
    ],
)
def test_audit_needs_fixed_pnpm(mods, monkeypatch, version, passes):
    calls = _fake_audit(monkeypatch, mods.local, PNPM_BUILD, {"pnpm": CLEAN_PNPM_REPORT}, pnpm_version=version)

    assert mods.local.do_checks(dev=False) is passes
    assert bool([cmd for cmd, _ in calls if cmd[0] == "pnpm"]) is passes


def test_audit_outside_project_skips_builds(mods, monkeypatch, capsys):
    _fake_audit(monkeypatch, mods.local, {}, {}, missing=("npm", "pnpm"))
    monkeypatch.setattr(mods.local, "config", None)

    assert mods.local.do_checks(dev=False) is True
    assert "skipping npm/pnpm audit" in capsys.readouterr().out


@pytest.mark.parametrize(("exit_code", "passes"), [(0, True), (1, False), (127, False)])
def test_audit_key_decides_by_exit_code(mods, monkeypatch, exit_code, passes):
    builds = {"x": {"kind": "exec", "command": "make", "audit": "make audit"}}
    calls = _fake_audit(monkeypatch, mods.local, builds, {}, shell_exits={"make audit": exit_code})

    assert mods.local.do_checks(dev=False) is passes
    assert ("make audit", None) in calls


def test_audit_key_replaces_builtin_audit(mods, monkeypatch):
    builds = {"b": {"kind": "pnpm", "source": "b", "audit": "pnpm audit --prod"}}
    calls = _fake_audit(monkeypatch, mods.local, builds, {}, missing=("pnpm",))

    assert mods.local.do_checks(dev=False) is True
    assert [cmd for cmd, _ in calls if cmd != ["uvx", *cmd[1:]]] == ["pnpm audit --prod"]


def test_exec_without_audit_key_is_not_audited(mods, monkeypatch):
    calls = _fake_audit(monkeypatch, mods.local, {"x": {"kind": "exec", "command": "make"}}, {})

    assert mods.local.do_checks(dev=False) is True
    assert [cmd for cmd, _ in calls if isinstance(cmd, str)] == []


def test_clean_exec_runs_clean_command(mods, monkeypatch):
    cmds = []
    monkeypatch.setattr(mods.utils, "system", cmds.append)

    mods.build._clean(_profile({}), "x", {"kind": "exec", "command": "make", "clean": "make clean"})

    assert cmds == ["make clean"]
