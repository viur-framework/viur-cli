"""Tests for the uv version check at startup and the scriptor login callback server.

Run: uv run --with pytest pytest tests
"""

import importlib
import queue
import socket
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
import warnings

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


def test_uv_version_check_uses_no_deprecated_api(cli_mod, monkeypatch):
    monkeypatch.setattr(cli_mod.subprocess, "check_output", _uv_prints("uv 0.0.1\n"))

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        result = CliRunner().invoke(cli_mod.cli, ["project", "--help"])

    assert result.exception is None
    assert "Your Version: 0.0.1" in result.output


class _FakeScriptorConfig(dict):
    saved = False

    def save(self):
        self.saved = True


@pytest.fixture
def login(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    mod = importlib.import_module("viur_cli.scriptor.login")
    # scriptor_config is None outside a viur project, so replace the whole object.
    monkeypatch.setattr(mod, "scriptor_config", _FakeScriptorConfig(cookies={}))
    return mod


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_login(login, monkeypatch):
    """Run ``ensure_login`` in a thread; the "browser" only records the URL it is asked to open.

    :return: The servers created so far, the thread's result holder and the opened URL.
    """
    servers, opened, result = [], queue.Queue(), {}
    make_server = login.make_server

    def spy(*args, **kwargs):
        servers.append(make_server(*args, **kwargs))
        return servers[-1]

    monkeypatch.setattr(login, "make_server", spy)
    monkeypatch.setattr(login.webbrowser, "open", opened.put)
    thread = threading.Thread(
        target=lambda: result.update(value=login.ensure_login("", host="https://viur.invalid")), daemon=True
    )
    thread.start()
    result["thread"] = thread
    # Generous: binding a wildcard address makes wsgiref resolve the host name, which can take seconds.
    return servers, result, opened.get(timeout=30)


def _redirect_target(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["redirect_to"][0]


def _origin(target):
    return target.rsplit("/", 1)[0]


def _deliver_cookie(target, cookie="viur_cookie_test=abc123; Path=/; HttpOnly"):
    query = urllib.parse.urlencode({"cookie": cookie, "app": "test"})
    # viur-core appends its parameters as "?&cookie=...&app=..." to a redirect_to without a query.
    return _get(f"{target}?&{query}")


def _get(url):
    # No proxy: the callback must be reached directly on this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def test_login_callback_listens_on_loopback_only(login, monkeypatch):
    monkeypatch.setattr(login, "PORT", _free_port())

    servers, result, url = _start_login(login, monkeypatch)
    target = _redirect_target(url)

    assert servers[0].socket.getsockname() == ("127.0.0.1", login.PORT)
    assert _origin(target) == f"http://localhost:{login.PORT}"

    # `localhost` may resolve to ::1 first; the client has to fall back to 127.0.0.1.
    assert _deliver_cookie(target) == 200
    result["thread"].join(timeout=5)

    assert result["value"] is True
    assert login.scriptor_config["cookies"] == {"viur_cookie_test": "abc123"}
    assert login.scriptor_config.saved


@pytest.fixture
def occupied_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock.getsockname()[1]


def test_login_uses_another_port_when_the_default_is_occupied(login, monkeypatch, capsys, occupied_port):
    monkeypatch.setattr(login, "PORT", occupied_port)

    servers, result, url = _start_login(login, monkeypatch)
    port = servers[0].server_port
    target = _redirect_target(url)

    assert port != occupied_port
    assert servers[0].socket.getsockname() == ("127.0.0.1", port)
    assert _origin(target) == f"http://localhost:{port}"

    assert _deliver_cookie(target) == 200
    result["thread"].join(timeout=5)

    assert result["value"] is True
    assert login.scriptor_config["cookies"] == {"viur_cookie_test": "abc123"}
    out = capsys.readouterr().out
    assert "WARNING" in out
    assert str(occupied_port) in out


def test_login_reports_unusable_ports_without_traceback(login, monkeypatch, capsys):
    opened = []

    def no_port(*args, **kwargs):
        raise OSError(98, "Address already in use")

    monkeypatch.setattr(login, "make_server", no_port)
    monkeypatch.setattr(login.webbrowser, "open", opened.append)

    assert login.ensure_login("", host="https://viur.invalid") is False

    assert opened == []
    out = capsys.readouterr().out
    assert "ERROR" in out
    assert str(login.PORT) in out


def test_login_keeps_equal_signs_in_the_cookie_value(login, monkeypatch):
    monkeypatch.setattr(login, "PORT", _free_port())

    servers, result, url = _start_login(login, monkeypatch)
    assert _deliver_cookie(_redirect_target(url), "viur_cookie_test=YWJjZA==; Path=/; HttpOnly") == 200
    result["thread"].join(timeout=5)

    assert result.get("value") is True
    assert login.scriptor_config["cookies"] == {"viur_cookie_test": "YWJjZA=="}


def test_login_stores_the_cookie_in_a_config_without_cookies(login, monkeypatch):
    monkeypatch.setattr(login, "scriptor_config", _FakeScriptorConfig())
    monkeypatch.setattr(login, "PORT", _free_port())

    servers, result, url = _start_login(login, monkeypatch)
    assert _deliver_cookie(_redirect_target(url)) == 200
    result["thread"].join(timeout=5)

    assert result.get("value") is True
    assert login.scriptor_config.get("cookies") == {"viur_cookie_test": "abc123"}
    assert login.scriptor_config.saved


def test_login_does_not_print_the_cookie(login, monkeypatch, capsys):
    monkeypatch.setattr(login, "PORT", _free_port())

    servers, result, url = _start_login(login, monkeypatch)
    assert _deliver_cookie(_redirect_target(url)) == 200
    result["thread"].join(timeout=5)

    assert result.get("value") is True
    captured = capsys.readouterr()
    assert "abc123" not in captured.out + captured.err
    assert "cookie=" not in captured.out + captured.err


def test_login_ignores_requests_that_are_not_the_callback(login, monkeypatch):
    monkeypatch.setattr(login, "PORT", _free_port())

    servers, result, url = _start_login(login, monkeypatch)
    target = _redirect_target(url)

    assert _get(f"{_origin(target)}/favicon.ico") == 404
    assert _get(f"{target}?app=test") == 400
    assert _get(f"{target}?cookie=&app=test") == 400
    assert result["thread"].is_alive()

    assert _deliver_cookie(target) == 200
    result["thread"].join(timeout=5)

    assert result.get("value") is True
    assert login.scriptor_config["cookies"] == {"viur_cookie_test": "abc123"}


def test_login_can_be_interrupted(login, monkeypatch):
    make_server = login.make_server

    def interrupted(*args, **kwargs):
        httpd = make_server(*args, **kwargs)
        httpd.handle_request = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
        return httpd

    monkeypatch.setattr(login, "PORT", _free_port())
    monkeypatch.setattr(login, "make_server", interrupted)
    monkeypatch.setattr(login.webbrowser, "open", lambda url: None)

    with pytest.raises(KeyboardInterrupt):
        login.ensure_login("", host="https://viur.invalid")


def test_login_accepts_the_cookie_only_with_its_own_nonce(login, monkeypatch):
    monkeypatch.setattr(login, "PORT", _free_port())

    servers, result, url = _start_login(login, monkeypatch)
    target = _redirect_target(url)
    origin, nonce = target.rsplit("/", 1)

    assert origin == f"http://localhost:{login.PORT}"
    assert len(nonce) >= 32
    foreign = "viur_cookie_test=foreign; Path=/"
    assert _deliver_cookie(origin, foreign) == 404
    assert _deliver_cookie(f"{origin}/", foreign) == 404
    assert _deliver_cookie(f"{origin}/{nonce[:-1]}", foreign) == 404
    assert _deliver_cookie(f"{origin}/{nonce}/x", foreign) == 404
    assert _deliver_cookie(f"{origin}/%C3%A4", foreign) == 404
    assert result["thread"].is_alive()

    assert _deliver_cookie(target) == 200
    result["thread"].join(timeout=5)

    assert result.get("value") is True
    assert login.scriptor_config["cookies"] == {"viur_cookie_test": "abc123"}


def test_login_uses_a_new_nonce_for_every_attempt(login, monkeypatch):
    targets = []
    for _ in range(2):
        monkeypatch.setattr(login, "PORT", _free_port())
        servers, result, url = _start_login(login, monkeypatch)
        targets.append(_redirect_target(url))
        assert _deliver_cookie(targets[-1]) == 200
        result["thread"].join(timeout=5)

    assert targets[0].rsplit("/", 1)[1] != targets[1].rsplit("/", 1)[1]
