"""Tests for the app.yaml handling of `viur cloud deploy app`.

Run: uv run --with pytest pytest tests
"""

import importlib
import types
from pathlib import Path

import pytest

APP_YAML = "service: $PROJECT_ID\nversion: $PROJECT_VERSION\nprofile: $CLI_PROFILE\ncustom: $CUSTOM\n"


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    # viur_cli.conf writes config files into the cwd on import - keep them out of the repo.
    monkeypatch.chdir(tmp_path)
    return importlib.import_module("viur_cli.cloud")


def _deploy(monkeypatch, cloud, appyaml="app.yaml", returncode=0, **profile_keys):
    """Run `deploy app` for a profile with the given extra keys, without running any command.

    :param appyaml: Name of the app.yaml inside the deploy folder; written with ``APP_YAML`` as content.
    :param returncode: Exit code of the faked gcloud; a non-zero one has to end the deploy with that code.
    :param profile_keys: Additional keys of the deployed profile.
    :return: The argv handed to ``subprocess.run`` and the content of the file its ``--appyaml`` named
        while the command ran, ``None`` without ``--appyaml``.
    """
    deploy_dir = Path("deploy")
    deploy_dir.mkdir()
    (deploy_dir / appyaml).write_text(APP_YAML)

    conf = {"application_name": "my-project", "version": "v1", "distribution_folder": "./deploy", **profile_keys}
    if appyaml != "app.yaml":
        conf["appyaml"] = appyaml

    # config is None outside a viur project, so replace the whole object.
    monkeypatch.setattr(cloud, "config", types.SimpleNamespace(get_profile=lambda profile: conf))
    monkeypatch.setattr(cloud, "create_req", lambda *args, **kwargs: None)

    seen = []

    def run(argv, **kwargs):
        paths = [arg.removeprefix("--appyaml=") for arg in argv if arg.startswith("--appyaml=")]
        seen.append((argv, Path(paths[0]).read_text() if paths else None))
        return types.SimpleNamespace(returncode=returncode)

    # Only `run` exists on the stand-in, so any other way to start a process fails the test.
    monkeypatch.setattr(cloud, "subprocess", types.SimpleNamespace(run=run))

    def deploy():
        cloud.deploy.callback(
            action="app",
            profile="dev",
            name=None,
            ext=None,
            yes=True,
            skip_checks=True,
            database=None,
            additional_args=(),
        )

    if returncode:
        with pytest.raises(SystemExit) as exit_info:
            deploy()
        assert exit_info.value.code == returncode
    else:
        deploy()

    assert len(seen) == 1
    argv, content = seen[0]
    assert argv[:3] == ["gcloud", "app", "deploy"]
    return argv, content


def test_custom_appyaml_without_substitution_is_passed_on(cloud, monkeypatch):
    argv, content = _deploy(monkeypatch, cloud, appyaml="app-dev.yaml")

    assert f"--appyaml={Path('deploy/app-dev.yaml').resolve()}" in argv
    assert content == APP_YAML


def test_default_appyaml_without_substitution_needs_no_flag(cloud, monkeypatch):
    argv, content = _deploy(monkeypatch, cloud)

    assert content is None
    assert Path("deploy/app.yaml").read_text() == APP_YAML


@pytest.mark.parametrize("key", ["appyaml_substitution", "appyaml_substitition"])
def test_substitution_key_in_both_spellings(cloud, monkeypatch, key):
    argv, content = _deploy(monkeypatch, cloud, **{key: {"$CUSTOM": "value"}})

    assert content == "service: my-project\nversion: v1\nprofile: dev\ncustom: value\n"
    # the original is restored and the temporary copy is gone
    assert [path.name for path in Path("deploy").iterdir()] == ["app.yaml"]
    assert Path("deploy/app.yaml").read_text() == APP_YAML


@pytest.mark.parametrize("key", ["appyaml_substitution", "appyaml_substitition"])
def test_substitution_true_replaces_builtin_patterns_only(cloud, monkeypatch, key):
    argv, content = _deploy(monkeypatch, cloud, **{key: True})

    assert content == "service: my-project\nversion: v1\nprofile: dev\ncustom: $CUSTOM\n"


def test_correct_spelling_wins_over_misspelled_key(cloud, monkeypatch):
    argv, content = _deploy(
        monkeypatch,
        cloud,
        appyaml_substitution={"$CUSTOM": "correct"},
        appyaml_substitition={"$CUSTOM": "misspelled"},
    )

    assert content.endswith("custom: correct\n")


def test_correct_spelling_can_switch_substitution_off(cloud, monkeypatch):
    argv, content = _deploy(monkeypatch, cloud, appyaml_substitution=False, appyaml_substitition=True)

    assert content is None


def test_failed_app_deploy_exits_with_gcloud_code_after_cleanup(cloud, monkeypatch):
    argv, content = _deploy(monkeypatch, cloud, returncode=3, appyaml_substitution=True)

    assert content.startswith("service: my-project\n")
    assert [path.name for path in Path("deploy").iterdir()] == ["app.yaml"]
    assert Path("deploy/app.yaml").read_text() == APP_YAML


@pytest.mark.parametrize("returncode", [0, 2])
@pytest.mark.parametrize(
    ("action", "database", "command"),
    [
        ("cloudfunction", None, ["gcloud", "run", "deploy"]),
        ("cron", None, ["gcloud", "app", "deploy"]),
        ("queue", None, ["gcloud", "app", "deploy"]),
        ("index", None, ["gcloud", "app", "deploy"]),
        ("index", "archive", ["gcloud", "datastore", "indexes"]),
    ],
)
def test_other_deploys_exit_with_gcloud_code(cloud, monkeypatch, action, database, command, returncode):
    Path("deploy").mkdir()
    Path("deploy/index.yaml").write_text("indexes:\n- kind: a\n")
    conf = {
        "application_name": "my-project",
        "distribution_folder": "./deploy",
        "gcloud": {"region": "europe-west3", "max-instances": 1, "functions": {"fn": {"gen": 2}}},
    }
    monkeypatch.setattr(cloud, "config", types.SimpleNamespace(get_profile=lambda profile: conf))
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return types.SimpleNamespace(returncode=returncode)

    monkeypatch.setattr(cloud, "subprocess", types.SimpleNamespace(run=run))

    def deploy():
        cloud.deploy.callback(
            action=action,
            profile="dev",
            name="fn",
            ext=None,
            yes=True,
            skip_checks=True,
            database=database,
            additional_args=(),
        )

    if returncode:
        with pytest.raises(SystemExit) as exit_info:
            deploy()
        assert exit_info.value.code == returncode
    else:
        deploy()

    assert [argv[:3] for argv in seen] == [command]
