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


def _prepare(monkeypatch, cloud, appyaml="app.yaml", returncode=0, **profile_keys):
    """Set up a deploy folder and a profile with the given extra keys; no command will really run.

    :param appyaml: Name of the app.yaml inside the deploy folder; written with ``APP_YAML`` as content.
    :param returncode: Exit code of the faked gcloud.
    :param profile_keys: Additional keys of the deployed profile.
    :return: A callable running `deploy app`, and the list it fills with one entry per faked gcloud call:
        the argv and the content of the file its ``--appyaml`` named while the command ran,
        ``None`` without ``--appyaml``.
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

    return deploy, seen


def _deploy(monkeypatch, cloud, appyaml="app.yaml", returncode=0, **profile_keys):
    """Run `deploy app` as set up by ``_prepare``; a non-zero ``returncode`` has to end it with that code.

    :return: The argv and ``--appyaml`` content of the one gcloud call.
    """
    deploy, seen = _prepare(monkeypatch, cloud, appyaml, returncode, **profile_keys)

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


def _assert_untouched():
    assert [path.name for path in Path("deploy").iterdir()] == ["app.yaml"]
    assert Path("deploy/app.yaml").read_text() == APP_YAML


@pytest.mark.parametrize("value", [8080, True, None, ["a"]])
def test_non_string_substitution_value_is_rejected(cloud, monkeypatch, capsys, value):
    deploy, seen = _prepare(monkeypatch, cloud, appyaml_substitution={"$CUSTOM": value})

    with pytest.raises(SystemExit) as exit_info:
        deploy()

    assert exit_info.value.code == 1
    assert "$CUSTOM" in capsys.readouterr().out
    assert seen == []
    _assert_untouched()


def test_failing_temp_file_write_leaves_nothing_behind(cloud, monkeypatch):
    deploy, seen = _prepare(monkeypatch, cloud, appyaml_substitution=True)
    write_text = Path.write_text

    def partial_write(self, data, *args, **kwargs):
        write_text(self, data[:5], *args, **kwargs)
        raise OSError("No space left on device")

    with monkeypatch.context() as patch, pytest.raises(OSError, match="No space left"):
        patch.setattr(Path, "write_text", partial_write)
        deploy()

    assert seen == []
    _assert_untouched()


def test_failing_appyaml_rename_leaves_nothing_behind(cloud, monkeypatch):
    deploy, seen = _prepare(monkeypatch, cloud, appyaml_substitution=True)

    def no_rename(self, target):
        raise PermissionError("rename denied")

    with monkeypatch.context() as patch, pytest.raises(PermissionError, match="rename denied"):
        patch.setattr(Path, "rename", no_rename)
        deploy()

    assert seen == []
    _assert_untouched()


@pytest.mark.parametrize("profile_keys", [{"appyaml_substitution": True}, {}])
def test_appyaml_hidden_by_a_killed_deploy_is_restored(cloud, monkeypatch, capsys, profile_keys):
    deploy, seen = _prepare(monkeypatch, cloud, **profile_keys)
    Path("deploy/app.yaml").rename("deploy/.app.yaml")

    deploy()

    assert "deploy/.app.yaml" in capsys.readouterr().out
    assert len(seen) == 1
    _assert_untouched()


def test_stale_hidden_appyaml_is_not_overwritten(cloud, monkeypatch, capsys):
    deploy, seen = _prepare(monkeypatch, cloud, appyaml_substitution=True)
    Path("deploy/.app.yaml").write_text("stale")

    with pytest.raises(SystemExit) as exit_info:
        deploy()

    assert exit_info.value.code == 1
    assert "deploy/.app.yaml" in capsys.readouterr().out
    assert seen == []
    assert sorted(path.name for path in Path("deploy").iterdir()) == [".app.yaml", "app.yaml"]
    assert Path("deploy/.app.yaml").read_text() == "stale"
    assert Path("deploy/app.yaml").read_text() == APP_YAML


def test_hidden_appyaml_is_left_alone_for_a_custom_appyaml(cloud, monkeypatch):
    deploy, seen = _prepare(monkeypatch, cloud, appyaml="app-dev.yaml")
    Path("deploy/.app.yaml").write_text("other")

    deploy()

    assert len(seen) == 1
    assert sorted(path.name for path in Path("deploy").iterdir()) == [".app.yaml", "app-dev.yaml"]
    assert Path("deploy/.app.yaml").read_text() == "other"


@pytest.mark.parametrize(
    ("profile_keys", "warns"),
    [
        ({"appyaml_substitition": True}, True),
        ({"appyaml_substitition": False}, True),
        ({"appyaml_substitition": True, "appyaml_substitution": True}, True),
        ({"appyaml_substitution": True}, False),
        ({}, False),
    ],
)
def test_misspelled_substitution_key_warns(cloud, monkeypatch, capsys, profile_keys, warns):
    _deploy(monkeypatch, cloud, **profile_keys)

    out = capsys.readouterr().out
    assert ("WARNING" in out) is warns
    assert ('"appyaml_substitition" is deprecated' in out) is warns
    assert ('"appyaml_substitution"' in out) is warns


@pytest.mark.parametrize("profile_keys", [{}, {"appyaml_substitution": True}])
@pytest.mark.parametrize("hidden", [False, True])
def test_custom_appyaml_next_to_app_yaml_is_refused(cloud, monkeypatch, capsys, profile_keys, hidden):
    deploy, seen = _prepare(monkeypatch, cloud, appyaml="app-dev.yaml", **profile_keys)
    files = {"app-dev.yaml": APP_YAML, "app.yaml": "default"} | ({".app.yaml": "other"} if hidden else {})
    for name, content in files.items():
        Path("deploy", name).write_text(content)

    with pytest.raises(SystemExit) as exit_info:
        deploy()

    assert exit_info.value.code == 1
    out = capsys.readouterr().out
    assert "deploy/app-dev.yaml" in out
    assert "deploy/app.yaml" in out
    assert seen == []
    assert {path.name: path.read_text() for path in Path("deploy").iterdir()} == files
