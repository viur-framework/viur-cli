#!/usr/bin/env python3
import contextvars
import urllib.parse
import webbrowser
from wsgiref.simple_server import WSGIRequestHandler, make_server
from ..conf import scriptor_config
from ..utils import echo_error, echo_warning

# The callback receives the session cookie, so it must not be reachable from other machines.
HOST = "127.0.0.1"
PORT = 60_000


def callback_app(environ: dict, start_response):
    qs = urllib.parse.parse_qs(environ["QUERY_STRING"])
    if "cookie" not in qs or "app" not in qs:
        start_response("400 Bad Request", [("Content-Type", "text/plain; charset=utf-8")])
        return [b"This is not a login callback."]
    callback_app.cookie.set(qs["cookie"][0])
    callback_app.app.set(qs["app"][0])
    start_response("200 OK", [("Content-Type", "text/plain; charset=utf-8")])
    return [b"This was successful. You can now close this site."]


callback_app.cookie = contextvars.ContextVar("Cookie")
callback_app.app = contextvars.ContextVar("App")


class QuietRequestHandler(WSGIRequestHandler):
    """Request handler that logs nothing.

    The request line of the login callback carries the session cookie, and the default
    handler prints every request line to stderr.
    """

    def log_message(self, format, *args):
        pass


def ensure_login(
    app: str,
    *,
    open_browser: bool = True,
    host: str = None,
) -> bool:
    """Log in through the browser and store the session cookie in the scriptor config.

    Starts a local callback server, sends the browser to ``get_cookie_for_app`` of the
    ViUR instance and waits for the redirect that carries the cookie.

    When port ``PORT`` is taken, a free port chosen by the system is used instead. That
    only works while ``conf.user.redirect_whitelist`` of the ViUR instance accepts any
    localhost port, which is its default.

    :param app: Project id; used to build the host when ``host`` is not given.
    :param open_browser: Open the login URL in the browser; when ``False`` it is only printed.
    :param host: Base URL of the ViUR instance, defaults to ``https://{app}.appspot.com``.
    :return: ``True`` once the cookie is stored, ``False`` when the callback server
        cannot be started.
    """
    try:
        httpd = make_server(HOST, PORT, callback_app, handler_class=QuietRequestHandler)
    except OSError as e:
        try:
            httpd = make_server(HOST, 0, callback_app, handler_class=QuietRequestHandler)
        except OSError:
            echo_error(f"Cannot listen on {HOST}:{PORT} for the login callback: {e.strerror or e}")
            return False
        echo_warning(
            f"Port {PORT} is not available ({e.strerror or e}), using port {httpd.server_port} instead. "
            f"If the server answers with 403 Forbidden, its redirect whitelist does not allow this port: "
            f"free port {PORT} and try again."
        )

    with httpd:
        sa = httpd.socket.getsockname()
        print("Serving HTTP on", sa[0], "port", sa[1], "...")

        if host is None:
            host = f"https://{app}.appspot.com"
        url = f"{host}/vi/user/get_cookie_for_app?redirect_to=http://localhost:{httpd.server_port}"
        if open_browser:
            webbrowser.open(url)
        else:
            print("Open this URL in your browser:")
            print(url)

        # Anything else that talks to the port (favicon request, port scan) must not end the wait.
        callback_app.cookie.set(None)
        while callback_app.cookie.get() is None:
            httpd.handle_request()

        cookie_str: str = callback_app.cookie.get()
        key, value = cookie_str.split(";", 1)[0].split("=", 1)
        scriptor_config.setdefault("cookies", {})[key] = value
        scriptor_config.save()

        return True
